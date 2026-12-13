"""
验证缺数据隔离后的集合语义、持久化查询和公共失败边界。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from contracts.common import PositionKey, Problem, Rejected, Security
from contracts.data import Bar, History, InputSpec, Quote, SourceResult, Stamp
from contracts.formulas import Definition, Dependencies, FormulaSnapshot, FormulaUse, Output, PositionContext
from contracts.ledger import Position, Unit, UnitConfig
from contracts.workflows import (
    Comparison,
    ConditionGroup,
    Edge,
    FormulaCondition,
    Graph,
    Member,
    PositionsNode,
    Pricing,
    RouteNode,
    RouteRule,
    SellNode,
    SetNode,
    SortNode,
    SortTerm,
    TakeNode,
    TradeRule,
)
from factors.engine import evaluate
from factors.validation import dependencies, select
from scheduler.calculation import Evidence, calculate_route
from scheduler.collections import combine
from scheduler.store import dump
from tests.market_fake import configure_batches
from tests.test_formula_engine import NOW, expression
from tests.test_workflow_calculation import SEC, _filters, _n, _snap
from tests.test_workflow_service import _finished, _ready

BAD = Security("SZ", "000001")


def _member(security, problem=None):
    return Member(security, (), {}, (), None, None, None, None, problem)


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
    unknown = replace(unknown, outputs={"old": {"out": 123}})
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
            assert "old" not in forward[0].outputs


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
        "niulai", "s", clock.now().date(), "ready", (SEC, BAD), clock.now(), snapshot_id="source-snapshot"
    )
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)
    return svc, formulas


def test_difference_does_not_reintroduce_skipped_member_and_api_keeps_reason(workflow_setup):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from api.workflows import router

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
    # 首次分流中 SEC 明确不满足进入「其他」，BAD 不可计算留在 skipped；
    # 第二次分流仅收到 BAD（不可计算）仍发布全部出口；差集保留确定存在的 SEC，绝不把未知的 BAD 当不存在。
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
    url = f"/api/workbench/results/{states['first'].result_id}"
    assert client.get(url + "/members", params={"port_id": "rule-1"}).json()["items"] == []
    assert client.get(url + "/members", params={"port_id": "other"}).json()["total"] == 1
    assert client.get(url + "/rejected-members").status_code == 404
    skipped = client.get(url + "/skipped-members", params={"port_id": "rule-1"}).json()
    assert skipped["total"] == 1
    assert skipped["items"][0]["problem"]["message"] == "缺少现价"
    assert skipped["items"][0]["problem"]["node_id"] == "first"
    # 重新从持久化存储读取仍保留原因。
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
        return replace(snap, definition=replace(snap.definition, text="out:DYNAINFO(26);"))

    formulas.snapshot.side_effect = snapshot
    formulas.dependencies.side_effect = lambda definition, use: dependencies(select(definition, use))
    formulas.evaluate.side_effect = evaluate

    def quote(security, deadline):
        problems = (
            (Problem("read_failed", "涨停来源读取失败", subject=security, field="upper_limit"),)
            if read_failed and security == BAD
            else ()
        )
        return Quote(
            security,
            Stamp(security.code, clock.now(), None, clock.now().date(), "行情"),
            Decimal(7),
            None,
            None,
            None,
            None if security == BAD else Decimal(8),
            None,
            (),
            (),
            None,
            problems=problems,
            high=None,
            volume_shares=None,
            amount=None,
            low=None,
        )

    market.quote.side_effect = quote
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
            "DYNAINFO(26)",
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
                        FormulaCondition(
                            snapshot.use, {name: Comparison("ge", 0, None) for name in snapshot.use.outputs}, "all"
                        ),
                    ),
                ),
            ),
        ),
    )
    members = tuple(_member(s) for s in ((BAD, SEC) if missing_first else (SEC, BAD)))

    def check() -> None:
        if service.clock.now() >= evidence.deadline:
            raise Rejected(Problem("expired", "原期限已到"))

    routed = calculate_route(service, "route", config, members, {dump(snapshot.use): snapshot}, {}, evidence, 60, check)
    (valid,) = routed.by_port["rule-1"]
    (skipped,) = routed.skipped
    assert routed.by_port["other"] == ()
    assert valid.subject == SEC and valid.outputs[snapshot.snapshot_id] == {"结果": 7}
    assert skipped.subject == BAD and skipped.problem is not None and skipped.problem.code == "missing_input"
    assert evidence.deadline == NOW + timedelta(seconds=119)
    assert tuple(evidence.stamps) == (SEC.code,)


def _position_setup(workflow_setup, count: int):
    svc, _, sources, market, formulas, ledger, execution, clock = workflow_setup
    unit = Unit("u1", UnitConfig("主单元", 10, "equal_batch"), False, Decimal(100000), Decimal(0), 0, ())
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

    # 前 5 份持有 >= 5 天进规则出口，中间 3 份持有 < 5 天进「其他」出口，后 2 份持有天数本身缺失再次进不可计算。
    def ledger_context(tx, pos: PositionKey, as_of, last, need_held_days=True):
        idx = int(pos.security.code[-2:])
        if idx >= 8:
            raise Rejected(Problem("missing_input", "持仓买入日记录缺失", subject=pos))
        held_days = 10 if idx < 5 else 2
        return PositionContext(pos, Decimal(10), now.date() - timedelta(days=held_days), held_days, None)

    ledger.context.side_effect = ledger_context
    sell_rule = TradeRule(1, Pricing("previous_close"))
    route_ma60 = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "高于均线",
                ConditionGroup("all", (FormulaCondition(ma60_use, {"均线": Comparison("gt", 0)}, "all"),)),
            ),
        ),
        show_incomputable=True,
    )
    route_held = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "持有满5日",
                ConditionGroup("all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", 5)}, "all"),)),
            ),
        ),
        show_incomputable=False,
    )
    sort_ma60 = SortNode("sort", "single", (SortTerm(ma60_use, "descending", 1),))
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r_ma60", route_ma60),
            _n("r_held", route_held),
            _n("sell_match", SellNode("sell", sell_rule)),
            _n("sell_other", SellNode("sell", sell_rule)),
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
    svc.authorize_entry(wid, "entry", True)
    run = svc.trigger(wid, "entry", rev, "ten-missing-ma60")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    # 10 份持仓全部缺少 MA60：r_ma60 仍发布全部出口，普通与兜底 0 命中但保留 10 条未知归属，不可计算出口交付 10 份及原因。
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

    # 下游按持有交易日数重判：5 份明确满足 + 3 份明确进兜底均恢复交易资格；2 份再次不可计算仍留在未连接的不可计算出口且可查原因。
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

    # 仅 5 + 3 = 8 份明确重判持仓生成卖出意图，后 2 份再次未知绝不生成意图。
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    sold_by_node = {
        nid: [intent.position for intent in intents if intent.node_id == nid] for nid in ("sell_match", "sell_other")
    }
    assert sold_by_node["sell_match"] == [p.position for p in positions[:5]]
    assert sold_by_node["sell_other"] == [p.position for p in positions[5:8]]

    # 排序节点非空输入全员不可计算仍阻断下游（ADR-0005）。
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
    # 独立正常路径：只有 p0 满足持有天数 >= 5；p1、p2 不满足。
    ledger.context.side_effect = lambda tx, pos, as_of, last, need_held_days=True: PositionContext(
        pos, Decimal(10), now.date() - timedelta(days=10), 10 if pos == p0 else 1, None
    )

    sell_rule = TradeRule(1, Pricing("previous_close"))
    route_ma60 = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "均线",
                ConditionGroup("all", (FormulaCondition(ma60_use, {"均线": Comparison("gt", 0)}, "all"),)),
            ),
        ),
        show_incomputable=True,
    )
    route_normal = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "正常路径",
                ConditionGroup("all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", 5)}, "all"),)),
            ),
        ),
    )
    route_const = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "纯常量",
                ConditionGroup("all", (FormulaCondition(const_use, {"常量": Comparison("gt", 0)}, "all"),)),
            ),
        ),
    )
    # 混合并集：正常路径（p0）与 不可计算->纯常量（p0, p1, p2）合并到卖出节点。
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r_ma60", route_ma60),
            _n("r_normal", route_normal),
            _n("r_const", route_const),
            _n("union", SetNode("set", "union")),
            _n("sell", SellNode("sell", sell_rule)),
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
    svc.authorize_entry(wid, "entry", True)
    run = svc.trigger(wid, "entry", rev, "mixed-union-const")
    _finished(svc, run.run_id)
    states = {s.node_id: s for s in svc.results(run.run_id).items}

    # 纯常量出口不能解除受限；p0 因有独立正常路径保留交易资格，p1、p2 被运行时复核拦截。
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
        from contracts.workflows import SourceNode

        sources.candidates.side_effect = Rejected(Problem("read_failed", "选股来源读取失败"))
        route_primary = RouteNode(
            "route",
            (
                RouteRule(
                    "rule-1",
                    "主条件",
                    ConditionGroup("all", (FormulaCondition(ma_use, {"均线": Comparison("gt", 0)}, "all"),)),
                ),
            ),
            show_incomputable=True,
        )
        route_alt = RouteNode(
            "route",
            (
                RouteRule(
                    "rule-1",
                    "替代",
                    ConditionGroup("all", (FormulaCondition(ma_use, {"均线": Comparison("gt", 1)}, "all"),)),
                ),
            ),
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
                ConditionGroup("all", (FormulaCondition(use, {out_name: Comparison("gt", 0)}, "all"),)),
            ),
        ),
        show_incomputable=True,
    )
    route_alt = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "替代",
                ConditionGroup("all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", 1)}, "all"),)),
            ),
        ),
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
