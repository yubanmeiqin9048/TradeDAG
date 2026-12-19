"""
验证缺数据隔离后的集合语义、持久化查询和公共失败边界。
"""

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from contracts.common import PositionKey, Problem, Rejected, Security
from contracts.data import Bar, History, InputSpec, Quote, Stamp
from contracts.formulas import Definition, Dependencies, FormulaSnapshot, FormulaUse, Output, PositionContext
from contracts.ledger import Position, Unit, UnitConfig
from contracts.sources import SourceResult
from contracts.workflows import (
    Comparison,
    ConditionGroup,
    ConstantOperand,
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
from scheduler.calculation import Evidence, RoundCache, calculate_route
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
    # 第二次分流仅收到 BAD（不可计算）仍发布全部出口；差集保留确定存在的 SEC，不把未知的 BAD 当不存在。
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
                            snapshot.use,
                            {name: Comparison("ge", ConstantOperand(0), None) for name in snapshot.use.outputs},
                            "all",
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
    assert valid.subject == SEC and valid.outputs[snapshot.snapshot_id] == {"结果": 7}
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
        ConditionGroup("all", (FormulaCondition(price.use, {"结果": Comparison("ge", ConstantOperand(1))}, "all"),)),
    )
    high_rule = RouteRule(
        "high",
        "最高价",
        ConditionGroup("all", (FormulaCondition(high.use, {"结果": Comparison("ge", ConstantOperand(1))}, "all"),)),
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
                ConditionGroup(
                    "all", (FormulaCondition(ma60_use, {"均线": Comparison("gt", ConstantOperand(0))}, "all"),)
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
                    "all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", ConstantOperand(5))}, "all"),)
                ),
            ),
        ),
        match_mode="exclusive",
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
    svc.authorize_entry(wid, "entry", "live", True)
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

    # 仅 5 + 3 = 8 份明确重判持仓生成卖出意图，后 2 份再次未知不生成意图。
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
                ConditionGroup(
                    "all", (FormulaCondition(ma60_use, {"均线": Comparison("gt", ConstantOperand(0))}, "all"),)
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
                    "all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", ConstantOperand(5))}, "all"),)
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
                    "all", (FormulaCondition(const_use, {"常量": Comparison("gt", ConstantOperand(0))}, "all"),)
                ),
            ),
        ),
        match_mode="exclusive",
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
    svc.authorize_entry(wid, "entry", "live", True)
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
                    ConditionGroup(
                        "all", (FormulaCondition(ma_use, {"均线": Comparison("gt", ConstantOperand(0))}, "all"),)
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
                        "all", (FormulaCondition(ma_use, {"均线": Comparison("gt", ConstantOperand(1))}, "all"),)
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
                    "all", (FormulaCondition(use, {out_name: Comparison("gt", ConstantOperand(0))}, "all"),)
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
                    "all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", ConstantOperand(1))}, "all"),)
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
    """
    上游分流不可计算的成员仅随带在下游规则出口的 skipped 中以支撑三态集合运算，
    不得从下游嵌套分流的「不可计算」出口被当作已通过上游规则的成员放行并借替代判断绕过上游条件。
    """
    svc, _, market, formulas, ledger, execution, clock, positions = _position_setup(workflow_setup, 2)
    now = clock.now()
    p_ok, p_bad = positions[0].position, positions[1].position
    ma60_use = FormulaUse("ma60", ("均线",), {}, InputSpec("day", "none", False, 60))
    vol_use = FormulaUse("vol", ("量比",), {}, InputSpec("day", "none", False, 5))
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

    sell_rule = TradeRule(1, Pricing("previous_close"))
    r1 = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "均线达标",
                ConditionGroup(
                    "all", (FormulaCondition(ma60_use, {"均线": Comparison("gt", ConstantOperand(0))}, "all"),)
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
                    "all", (FormulaCondition(vol_use, {"量比": Comparison("gt", ConstantOperand(0))}, "all"),)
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
                    "all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", ConstantOperand(5))}, "all"),)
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
            _n("sell", SellNode("sell", sell_rule)),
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

    # p_ok 通过 r1 但在 r2 不可计算：进入 r2.incomputable 并在 r3 经持有天数重判卖出；
    # p_bad 在 r1 就已不可计算（未确认通过 r1.rule-1），只能留在 r2.incomputable 的 skipped 中，不经 r3 卖出。
    assert [m.subject for m in svc.port_members(run.run_id, "r2", "incomputable").items] == [p_ok]
    assert [m.subject for m in svc.port_members(run.run_id, "r2", "incomputable", skipped=True).items] == [p_bad]
    trace = svc.member_trace(run.run_id, p_bad)
    assert [(hop.node_id, hop.port_id) for hop in trace.hops if hop.node_kind == "route"] == [("r1", "incomputable")]
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position for intent in intents] == [p_ok]


def test_all_unknown_take_and_set_stay_partial_for_downstream_union_and_intersection(workflow_setup) -> None:
    """
    截取或集合运算在当前仅有未知成员时应交付 partial 而非 not_computable，
    以免阻断下游并集保留独立正常路径，或阻断下游交集利用确定排除分支消去未知成员。
    """
    svc, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    c_other = Security("SH", "600002")
    unit = Unit("u1", UnitConfig("主单元", 10, "equal_batch"), False, Decimal(100000), Decimal(0), 0, ())
    ledger.units.side_effect = lambda tx, ids: (unit,) if "u1" in ids else ()

    def candidates(plugin_id, strategy_id, day, deadline):
        members = (BAD, SEC) if strategy_id == "s1" else (c_other,)
        return SourceResult(
            plugin_id, strategy_id, day, "ready", members, clock.now(), snapshot_id=f"snap-{strategy_id}"
        )

    from contracts.sources import Strategy

    sources.strategies.return_value = (Strategy("niulai", "s1", "策略1"), Strategy("niulai", "s2", "策略2"))
    sources.candidates.side_effect = candidates
    formulas.snapshot.side_effect = _snap
    formulas.dependencies.return_value = Dependencies((), (), (), 0)

    def evaluate_fn(snapshot, inputs):
        if inputs.subject == BAD:
            raise Rejected(Problem("missing_input", "缺少现价", subject=BAD))
        return {"out": -1}

    formulas.evaluate.side_effect = evaluate_fn
    from contracts.workflows import BuyNode, SourceNode

    use = FormulaUse("f", ("out",), {}, InputSpec("day", "none", False, 1))
    route = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "满足",
                ConditionGroup("all", (FormulaCondition(use, {"out": Comparison("ge", ConstantOperand(0))}, "all"),)),
            ),
        ),
        match_mode="exclusive",
    )
    buy_rule = TradeRule(1, Pricing("previous_close"))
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
            _n("buy_union", BuyNode("buy", ("u1",), buy_rule)),
        ),
        (
            Edge("e0", "s1", "out", "r1", "in", "data"),
            Edge("e1", "r1", "rule-1", "take_empty_unknown", "in", "data"),
            Edge("e2", "take_empty_unknown", "out", "u_with_other", "in", "data"),
            Edge("e3", "r1", "other", "u_with_other", "in", "data"),
            Edge("e4", "take_empty_unknown", "out", "i_definitive_exclude", "in", "data"),
            Edge("e5", "s2", "out", "i_definitive_exclude", "in", "data"),
            # diff_all_unknown: minuend 只有 BAD（通过 take 截取不到有效成员）无法单独构造，改用 r1.other 与 s1 交集?
            # 用 s1 \ r1.other 的交集：先测 s1 \ r1.rule-1 与 s2 并集；另加 r1.rule-1 \ s2（全未知）与 s2 并集。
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
    # 交集另一分支 s2 确定不包含 BAD，也不包含 r1.rule-1 中任何成员 -> 确定排除，得到成功空集。
    assert states["i_definitive_exclude"].status == "succeeded"
    assert states["i_definitive_exclude"].total == 0 and states["i_definitive_exclude"].skipped_total == 0
    # 全未知差集不阻断下游并集，s2 中的正常成员 c_other 正常生成买入意图，BAD 不生成意图。
    assert states["diff_all_unknown"].status == "partial"
    assert states["u_after_diff"].status == "partial"
    assert [m.subject for m in svc.members(states["u_after_diff"].result_id).items] == [c_other]
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position.security for intent in intents] == [c_other]


def test_difference_subtrahend_unknown_keeps_minuend_metadata_and_never_emits_trade_intent(workflow_setup) -> None:
    """
    差集减数存在未知成员时，保留被减数持仓元数据与减数未知原因，不把未知当作不存在，不生成交易意图。
    """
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
        if inputs.subject == p1:
            raise Rejected(Problem("missing_input", "缺少报价", subject=p1))
        return {"out": -1}

    formulas.evaluate.side_effect = evaluate_fn
    use = FormulaUse("f", ("out",), {}, InputSpec("day", "none", False, 1))
    route = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "满足",
                ConditionGroup("all", (FormulaCondition(use, {"out": Comparison("ge", ConstantOperand(0))}, "all"),)),
            ),
        ),
        match_mode="exclusive",
    )
    sell_rule = TradeRule(1, Pricing("previous_close"))
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1",))),
            _n("r1", route),
            _n("diff", SetNode("set", "difference")),
            _n("sell", SellNode("sell", sell_rule)),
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
    assert [(m.subject, m.shares) for m in delivered] == [(p2, 300)]
    assert len(skipped) == 1
    assert skipped[0].subject == p1 and skipped[0].shares == 200
    assert skipped[0].problem is not None and skipped[0].problem.code == "missing_input"
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position for intent in intents] == [p2]


def test_combine_difference_with_unknown_subtrahend_preserves_minuend_source_and_shares() -> None:
    """
    差集被减数有效而减数未知时，保留被减数的来源标识与持仓股数，同时记录减数未知原因。
    """
    pos = PositionKey("u1", SEC)
    minuend = Member(PositionKey("u1", replace(SEC, name="浦发")), ("src-a",), {}, (), None, None, None, 200)
    sub_unknown = Member(
        pos, ("src-b",), {}, (), None, None, None, None, Problem("missing_input", "减数缺价", subject=pos)
    )
    out = combine(SetNode("set", "difference"), (("minuend", (minuend,)), ("subtrahend", (sub_unknown,))))
    assert len(out) == 1
    assert out[0].subject == pos
    assert out[0].shares == 200
    assert out[0].security.name == "浦发"
    assert "src-a" in out[0].source_ids
    assert out[0].problem is not None and out[0].problem.code == "missing_input"


@pytest.mark.parametrize("independent", [False, True])
def test_same_route_multi_ports_into_same_set_fanout_nested_and_empty_merges(workflow_setup, independent) -> None:
    """
    同一条件分流的不同出口可接入同一集合运算（并集/交集/差集 minuend 与 subtrahend），
    并支持同一出口多连、任意无环嵌套与空输入/零命中空集汇合（无隐式合并或成对约束）。
    """
    from contracts.sources import Strategy
    from contracts.workflows import BuyNode, SourceNode

    svc, _, sources, _, formulas, ledger, execution, clock = workflow_setup
    s_a, s_b, s_c = Security("SH", "600001"), Security("SH", "600002"), Security("SH", "600003")
    unit = Unit("u1", UnitConfig("主单元", 10, "equal_batch"), False, Decimal(100000), Decimal(0), 0, ())
    ledger.units.side_effect = lambda tx, ids: (unit,) if "u1" in ids else ()
    sources.strategies.return_value = (Strategy("niulai", "main", "主来源"), Strategy("niulai", "empty", "空来源"))

    def candidates(plugin_id, strategy_id, day, deadline):
        members = (s_a, s_b, s_c) if strategy_id == "main" else ()
        return SourceResult(
            plugin_id, strategy_id, day, "ready", members, clock.now(), snapshot_id=f"snap-{strategy_id}"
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
                ConditionGroup("all", (FormulaCondition(use, {"out": Comparison("ge", ConstantOperand(20))}, "all"),)),
            ),
            RouteRule(
                "tier-10",
                "中档",
                ConditionGroup("all", (FormulaCondition(use, {"out": Comparison("ge", ConstantOperand(10))}, "all"),)),
            ),
        ),
        match_mode="exclusive",
    )
    if independent:
        r1 = replace(r1, match_mode="independent")
    # 嵌套分流 r2 对 tier-20 要求 >= 50（零命中，产生成功空集）
    r2_nested = RouteNode(
        "route",
        (
            RouteRule(
                "ultra",
                "超高档",
                ConditionGroup("all", (FormulaCondition(use, {"out": Comparison("ge", ConstantOperand(50))}, "all"),)),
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
                ConditionGroup("all", (FormulaCondition(use, {"out": Comparison("ge", ConstantOperand(0))}, "all"),)),
            ),
        ),
        match_mode="exclusive",
    )
    buy_rule = TradeRule(1, Pricing("previous_close"))
    graph = Graph(
        (
            _n("src_main", SourceNode("source", "niulai", "main")),
            _n("src_empty", SourceNode("source", "niulai", "empty")),
            _n("r1", r1),
            _n("r2", r2_nested),
            _n("r_empty", r_empty),
            # 同一分流节点 r1 的两个不同出口连到同一并集/交集/差集
            _n("u_same", SetNode("set", "union")),
            _n("i_same", SetNode("set", "intersection")),
            _n("d_same", SetNode("set", "difference")),
            # 零命中嵌套出口 + 空来源出口 + 非空出口汇合
            _n("u_with_empties", SetNode("set", "union")),
            _n("buy", BuyNode("buy", ("u1",), buy_rule)),
        ),
        (
            Edge("e0", "src_main", "out", "r1", "in", "data"),
            Edge("e1", "src_empty", "out", "r_empty", "in", "data"),
            # r1.tier-20 多连：到 r2、u_same、i_same、d_same(minuend)
            Edge("e2", "r1", "tier-20", "r2", "in", "data"),
            Edge("e3", "r1", "tier-20", "u_same", "in", "data"),
            Edge("e4", "r1", "tier-10", "u_same", "in", "data"),
            Edge("e5", "r1", "tier-20", "i_same", "in", "data"),
            Edge("e6", "r1", "tier-10", "i_same", "in", "data"),
            Edge("e7", "r1", "tier-20", "d_same", "minuend", "data"),
            Edge("e8", "r1", "tier-10", "d_same", "subtrahend", "data"),
            # 空集汇合（r2.ultra 零命中 + r_empty.hit 空输入 + u_same 非空）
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
    # 嵌套零命中出口与空来源出口均交付成功空集且可查，并集不悬挂等待
    assert svc.port_members(run.run_id, "r2", "ultra").items == ()
    assert [m.subject for m in svc.port_members(run.run_id, "r2", "other").items] == [s_a]
    assert svc.port_members(run.run_id, "r_empty", "hit").items == ()
    assert [m.subject for m in svc.members(states["u_with_empties"].result_id).items] == [s_a, s_b]
    # 扇出 4 个下游不重复计算 r1：全轮同快照求值仅按 3 只唯一成员各求值一次（缓存复用）
    assert eval_calls == 3
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position.security for intent in intents] == [s_a, s_b]


def test_position_multipath_merge_no_share_inflation_and_distinct_units_preserved(workflow_setup) -> None:
    """
    同一持仓经多路并集汇合按 PositionKey 去重且不增量；
    同一证券在不同交易单元的持仓各自按实际上下文独立分流与汇合，互不覆盖。
    """
    svc, _, _, formulas, ledger, execution, clock, _ = _position_setup(workflow_setup, 0)
    now = clock.now()
    u1 = Unit("u1", UnitConfig("单元一", 10, "equal_batch"), False, Decimal(100000), Decimal(0), 0, ())
    u2 = Unit("u2", UnitConfig("单元二", 10, "equal_batch"), False, Decimal(100000), Decimal(0), 0, ())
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

    # u1 持有 10 天（两条路径均命中），u2 持有 2 天（仅进入第二条路径的「其他」出口）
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
                    "all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", ConstantOperand(5))}, "all"),)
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
                    "all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", ConstantOperand(3))}, "all"),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    sell_rule = TradeRule(1, Pricing("previous_close"))
    graph = Graph(
        (
            _n("pos", PositionsNode("positions", ("u1", "u2"))),
            _n("r_long", r_long),
            _n("r_mid", r_mid),
            # p_u1 同时从 r_long.r-long 和 r_mid.r-mid 两条路径汇合；p_u2 从 r_mid.other 汇合
            _n("u_merge", SetNode("set", "union")),
            _n("sell", SellNode("sell", sell_rule)),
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

    # u1 仅命中 r-long / r-mid；u2 仅命中 other，各自独立按原单元判断
    assert [m.subject for m in svc.port_members(run.run_id, "r_long", "r-long").items] == [p_u1]
    assert [m.subject for m in svc.port_members(run.run_id, "r_long", "other").items] == [p_u2]
    # 并集后 p_u1 去重且 shares 仍为 100（不翻倍成 200）；p_u2 独立保留且 shares 为 300
    merged = svc.members(states["u_merge"].result_id).items
    assert [(m.subject, m.shares) for m in merged] == [(p_u1, 100), (p_u2, 300)]
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    assert [intent.position for intent in intents] == [p_u1, p_u2]


def test_unknown_members_do_not_consume_take_slots_and_intersection_preserves_restriction(workflow_setup) -> None:
    """
    1. 未知成员不占 TakeNode 有效截取名额，有效成员正常取满前 count 个，未知成员留在 skipped 不交易；
    2. 交集包含混合路径时，仅同时具备独立正常路径的成员保留交易资格，受限成员仍被运行时复核拦截。
    """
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

    # p0 缺历史（不可计算）；p1, p2, p3 有效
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
    # 独立正常路径：只有 p1 满足持有 >= 5 天；p0 仅从 r_ma.incomputable -> r_const 路径进入混合并集
    ledger.context.side_effect = lambda tx, pos, as_of, last, need_held_days=True: PositionContext(
        pos, Decimal(10), now.date() - timedelta(days=10), 10 if pos == p1 else 1, None
    )

    sell_rule = TradeRule(1, Pricing("previous_close"))
    r_ma = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "均线",
                ConditionGroup(
                    "all", (FormulaCondition(ma_use, {"均线": Comparison("gt", ConstantOperand(0))}, "all"),)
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
                    "all", (FormulaCondition(held_use, {"持有天数": Comparison("ge", ConstantOperand(5))}, "all"),)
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
                    "all", (FormulaCondition(const_use, {"常量": Comparison("gt", ConstantOperand(0))}, "all"),)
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
            _n("sell_take", SellNode("sell", sell_rule)),
            _n("r_held", r_held),
            _n("r_const", r_const),
            _n("u_mixed", SetNode("set", "union")),
            _n("i_mixed", SetNode("set", "intersection")),
            _n("sell_inter", SellNode("sell", sell_rule)),
        ),
        (
            Edge("e0", "pos", "out", "r_ma", "in", "data"),
            # 路径 A：r_ma.rule-1（有效 [p1, p2, p3] + 未知 [p0]）-> take(2) -> sell_take
            Edge("e1", "r_ma", "rule-1", "take2", "in", "data"),
            Edge("e2", "take2", "out", "sell_take", "in", "data"),
            # 路径 B：混合并集 (r_held.rule-1[p1正常] ∪ r_ma.incomputable->r_const[p0受限]) 与 pos 求交集 -> sell_inter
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

    # take2 有效名额取满前 2 个有效成员 [p1, p2]，未知的 p0 不占名额且保留在 skipped 中
    assert [m.subject for m in svc.members(states["take2"].result_id).items] == [p1, p2]
    assert [m.subject for m in svc.members(states["take2"].result_id, skipped=True).items] == [p0]
    # 交集 i_mixed 含 p1(正常) 与 p0(受限)，sell_inter 仅放行 p1、拦截受限的 p0
    inter_members = svc.members(states["i_mixed"].result_id).items
    assert [(m.subject, m.trade_restricted) for m in inter_members] == [(p0, True), (p1, False)]
    assert states["sell_inter"].status == "partial"
    assert [m.subject for m in svc.members(states["sell_inter"].result_id).items] == [p1]
    execution.plan_batch.assert_called_once()
    intents = execution.plan_batch.call_args.args[0].intents
    by_node = {
        nid: [intent.position for intent in intents if intent.node_id == nid] for nid in ("sell_take", "sell_inter")
    }
    assert by_node["sell_take"] == [p1, p2]
    assert by_node["sell_inter"] == [p1]
