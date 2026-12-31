from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal as D
from unittest.mock import Mock

import pytest
from tradedag_sdk.data import Bar, History, InputSpec, Quote, Stamp

from tradedag.formula.builtins import BUILTIN_FORMULAS
from tradedag.formula.engine import evaluate, matches
from tradedag.formula.models import (
    ConstantValue,
    ExpressionValue,
    FieldRefValue,
    FormulaOutputValue,
    FormulaSnapshot,
    FormulaUse,
    KlineInput,
)
from tradedag.formula.validation import dependencies, select
from tradedag.kernel.types import BEIJING, Problem, Rejected, Security
from tradedag.market.models import MarketData
from tradedag.workflow.graph import analyze, dump
from tradedag.workflow.models import (
    CompareCondition,
    Comparison,
    ComputedField,
    ComputeNode,
    ConditionGroup,
    Edge,
    Graph,
    ManualSchedule,
    Member,
    Node,
    RouteNode,
    RouteRule,
    SecuritiesNode,
    SetNode,
    SortNode,
    SortTerm,
    TriggerNode,
)
from tradedag.workflow.nodes.common import Evidence, NodeEvalEnv, RoundCache
from tradedag.workflow.nodes.compute import calculate_compute
from tradedag.workflow.nodes.route import calculate_route
from tradedag.workflow.nodes.transform import calculate_sort

NOW = datetime(2026, 11, 20, 14, 0, tzinfo=BEIJING)
STAMP = Stamp("in-1", NOW, NOW, NOW.date(), "test")
SEC_A = Security("SH", "600519", "贵州茅台")
SEC_B = Security("SZ", "000001", "平安银行")
HS300 = Security("SH", "000300", "沪深300")
SPEC = InputSpec("day", "none", False, 10)
KLINE = KlineInput("day", "none", False, None)


def _quote(sec: Security, last: float | None, prev: float = 10.0, *, problems: tuple[Problem, ...] = ()) -> Quote:
    rate = D(str(last)) / D(str(prev)) - 1 if last is not None and prev else None
    return Quote(
        sec,
        STAMP,
        D(str(last)) if last is not None else None,
        D(str(prev)),
        D(str(prev)),
        rate,
        (),
        (),
        None,
        high=D(str(last)) if last is not None else None,
        low=D(str(prev)),
        volume_shares=D(100000),
        amount=D(1000000),
        problems=problems,
    )


def _history(sec: Security, closes: list[float]) -> History:
    bars = tuple(
        Bar(
            start=NOW - timedelta(days=len(closes) - i),
            end=NOW - timedelta(days=len(closes) - i) + timedelta(hours=1),
            open=D(str(c)),
            high=D(str(c)),
            low=D(str(c)),
            close=D(str(c)),
            volume_shares=D(10000),
            amount=D(100000),
            complete=True,
        )
        for i, c in enumerate(closes)
    )
    return History(sec, SPEC, STAMP, bars)


def _mock_service(quotes: Mapping[Security, Quote | Problem], histories: Mapping[Security, History]) -> Mock:
    service = Mock(
        spec=NodeEvalEnv,
        clock=Mock(),
        formulas=Mock(),
        market=Mock(spec_set=MarketData),
    )
    service.clock.now.return_value = NOW
    service.formulas.dependencies.side_effect = lambda d, u: dependencies(select(d, u))
    service.formulas.evaluate.side_effect = evaluate
    service.formulas.matches.side_effect = matches
    service.market.cached_name.return_value = None
    service.market.quote_many.side_effect = lambda secs, dl, *, fields: {
        s: quotes.get(s, Problem("missing_input", "无报价", subject=s)) for s in secs
    }
    service.market.history.side_effect = lambda sec, spec, as_of, dl: histories[sec]
    service.market.history_many.side_effect = lambda secs, spec, as_of, dl, *, refresh=False: {
        s: histories[s] for s in secs
    }
    service.market.facts_many.side_effect = lambda secs, dl, *, fields: {
        s: Problem("missing_input", "无事实", subject=s) for s in secs
    }
    return service


def test_compute_node_sequential_fields_dynamic_param_and_downstream_route_sort() -> None:
    price_dev = next(d for d in BUILTIN_FORMULAS if d.formula_id == "builtin-price-deviation")
    ma_use = FormulaUse(
        "builtin-price-deviation",
        ("偏离率",),
        {"BASE": FieldRefValue("computed", "五日均线")},
        None,
    )
    compute_cfg = ComputeNode(
        "compute",
        (
            ComputedField("五日均线", ExpressionValue("MA(CLOSE, 5)", KLINE)),
            ComputedField("均线偏离", FormulaOutputValue(ma_use, "偏离率")),
            ComputedField("基准涨幅", FieldRefValue("market", "change_rate", security=HS300), unit="percent"),
            ComputedField("超额涨幅", ExpressionValue("DYNAINFO(14) - 基准涨幅"), unit="percent"),
        ),
    )
    quotes = {
        SEC_A: _quote(SEC_A, 11.0, 10.0),
        SEC_B: _quote(SEC_B, 9.5, 10.0),
        HS300: _quote(HS300, 10.2, 10.0),
    }
    histories = {
        SEC_A: _history(SEC_A, [10.0] * 10),
        SEC_B: _history(SEC_B, [10.0] * 10),
    }
    service = _mock_service(quotes, histories)
    rows = (
        Member(SEC_A, (), (), None, None, None, None),
        Member(SEC_B, (), (), None, None, None, None),
    )
    snap = FormulaSnapshot("s-dev", "r1", price_dev, ma_use)
    cache = RoundCache()
    evidence = Evidence(NOW + timedelta(minutes=1))

    computed = calculate_compute(
        service, "c1", "指标计算", compute_cfg, rows, {dump(ma_use): snap}, cache, evidence, 60, lambda: None
    )
    assert len(computed) == 2
    by_sec = {m.security: {cv.name: cv for cv in m.computed_fields} for m in computed}
    assert by_sec[SEC_A]["五日均线"].value == pytest.approx(10.0)
    assert by_sec[SEC_A]["均线偏离"].value == pytest.approx(0.10)
    assert by_sec[SEC_A]["基准涨幅"].value == pytest.approx(0.02)
    assert by_sec[SEC_A]["超额涨幅"].value == pytest.approx(0.08)
    assert by_sec[SEC_A]["超额涨幅"].computed_at == NOW
    assert by_sec[SEC_B]["均线偏离"].value == pytest.approx(-0.05)
    assert by_sec[SEC_B]["超额涨幅"].value == pytest.approx(-0.07)

    route_cfg = RouteNode(
        "route",
        (
            RouteRule(
                "strong",
                "跑赢大盘",
                ConditionGroup(
                    "all",
                    (CompareCondition(FieldRefValue("computed", "超额涨幅"), Comparison("gt", ConstantValue(0.0))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    routed = calculate_route(service, "r1", route_cfg, computed, {}, cache, evidence, 60, lambda: None)
    assert [m.security for m in routed.by_port["strong"]] == [SEC_A]
    assert [m.security for m in routed.by_port["other"]] == [SEC_B]

    sort_cfg = SortNode(
        "sort",
        "lexicographic",
        (SortTerm(value=FieldRefValue("computed", "均线偏离"), direction="descending", weight=1.0),),
    )
    sorted_rows = calculate_sort(service, "s1", sort_cfg, computed, {}, cache, evidence, 60, lambda: None).members
    assert [m.security for m in sorted_rows] == [SEC_A, SEC_B]
    assert [m.rank for m in sorted_rows] == [1, 2]


def test_same_source_dedup_and_different_source_disambiguation_in_graph_and_runtime() -> None:
    trig = Node("t1", 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual")))
    secs = Node("s1", 100, 0, True, SecuritiesNode("securities", (SEC_A,)))
    comp_a = Node(
        "ca", 200, 0, True, ComputeNode("compute", (ComputedField("得分", ConstantValue(80.0)),)), name="计算A"
    )
    comp_b = Node(
        "cb", 200, 100, True, ComputeNode("compute", (ComputedField("得分", ConstantValue(90.0)),)), name="计算B"
    )
    union = Node("u1", 300, 0, True, SetNode("set", "union"))
    ambiguous_route = Node(
        "r1",
        400,
        0,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "p1",
                    "高分",
                    ConditionGroup(
                        "all",
                        (CompareCondition(FieldRefValue("computed", "得分"), Comparison("gt", ConstantValue(85.0))),),
                    ),
                ),
            ),
            match_mode="exclusive",
        ),
    )
    edges = (
        Edge("e1", "t1", "start", "s1", "start", "start"),
        Edge("e2", "s1", "out", "ca", "in", "data"),
        Edge("e3", "s1", "out", "cb", "in", "data"),
        Edge("e4", "ca", "out", "u1", "in", "data"),
        Edge("e5", "cb", "out", "u1", "in", "data"),
        Edge("e6", "u1", "out", "r1", "in", "data"),
    )
    with pytest.raises(Rejected) as err:
        analyze(Graph((trig, secs, comp_a, comp_b, union, ambiguous_route), edges))
    assert err.value.problem.code == "invalid"
    assert "来源" in err.value.problem.message

    disambiguated_route = replace(
        ambiguous_route,
        config=RouteNode(
            "route",
            (
                RouteRule(
                    "p1",
                    "高分",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FieldRefValue("computed", "得分", source_node_id="cb"),
                                Comparison("gt", ConstantValue(85.0)),
                            ),
                        ),
                    ),
                ),
            ),
            match_mode="exclusive",
        ),
    )
    analyze(Graph((trig, secs, comp_a, comp_b, union, disambiguated_route), edges))

    r_left = Node(
        "rl",
        250,
        -50,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "ok",
                    "左",
                    ConditionGroup(
                        "all", (CompareCondition(FieldRefValue("market", "last"), Comparison("gt", ConstantValue(0))),)
                    ),
                ),
            ),
            match_mode="exclusive",
        ),
    )
    r_right = Node(
        "rr",
        250,
        50,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "ok",
                    "右",
                    ConditionGroup(
                        "all", (CompareCondition(FieldRefValue("market", "last"), Comparison("gt", ConstantValue(0))),)
                    ),
                ),
            ),
            match_mode="exclusive",
        ),
    )
    diamond_graph = Graph(
        (trig, secs, comp_a, r_left, r_right, union, ambiguous_route),
        (
            Edge("e1", "t1", "start", "s1", "start", "start"),
            Edge("e2", "s1", "out", "ca", "in", "data"),
            Edge("e3", "ca", "out", "rl", "in", "data"),
            Edge("e4", "ca", "out", "rr", "in", "data"),
            Edge("e5", "rl", "ok", "u1", "in", "data"),
            Edge("e6", "rr", "ok", "u1", "in", "data"),
            Edge("e7", "u1", "out", "r1", "in", "data"),
        ),
    )
    analyze(diamond_graph)


def test_explicit_fallback_handles_missing_field_while_public_failure_propagates() -> None:
    compute_cfg = ComputeNode(
        "compute",
        (
            ComputedField(
                "安全现价",
                FieldRefValue("market", "last", fallback=FieldRefValue("market", "previous_close")),
            ),
        ),
    )
    quotes = {
        SEC_A: _quote(SEC_A, 12.0, 10.0),
        SEC_B: _quote(SEC_B, None, 10.0),
    }
    service = _mock_service(quotes, {})
    rows = (
        Member(SEC_A, (), (), None, None, None, None),
        Member(SEC_B, (), (), None, None, None, None),
    )
    computed = calculate_compute(
        service,
        "c1",
        "回退测试",
        compute_cfg,
        rows,
        {},
        RoundCache(),
        Evidence(NOW + timedelta(minutes=1)),
        60,
        lambda: None,
    )
    by_sec = {m.security: m.computed_fields[0].value for m in computed}
    assert by_sec[SEC_A] == pytest.approx(12.0)
    assert by_sec[SEC_B] == pytest.approx(10.0)

    service.market.quote_many.side_effect = Rejected(Problem("read_failed", "行情源不可用"))
    with pytest.raises(Rejected) as public_err:
        calculate_compute(
            service,
            "c1",
            "故障测试",
            compute_cfg,
            rows,
            {},
            RoundCache(),
            Evidence(NOW + timedelta(minutes=1)),
            60,
            lambda: None,
        )
    assert public_err.value.problem.code == "read_failed"


def test_compute_node_evaluates_kline_bar_expressions() -> None:
    compute_cfg = ComputeNode(
        "compute",
        (
            ComputedField("K收", ExpressionValue("CLOSE", KLINE)),
            ComputedField("K开", ExpressionValue("OPEN", KLINE)),
            ComputedField("K高", ExpressionValue("HIGH", KLINE)),
            ComputedField("K低", ExpressionValue("LOW", KLINE)),
            ComputedField("K量", ExpressionValue("VOL", KLINE)),
            ComputedField("K额", ExpressionValue("AMOUNT", KLINE)),
        ),
    )
    histories = {SEC_A: _history(SEC_A, [10.0, 11.5])}
    service = _mock_service({}, histories)
    computed = calculate_compute(
        service,
        "c-kline",
        "K线字段",
        compute_cfg,
        (Member(SEC_A, (), (), None, None, None, None),),
        {},
        RoundCache(),
        Evidence(NOW + timedelta(minutes=1)),
        60,
        lambda: None,
    )
    vals = {cv.name: cv.value for cv in computed[0].computed_fields}
    assert vals["K收"] == pytest.approx(11.5)
    assert vals["K开"] == pytest.approx(11.5)
    assert vals["K高"] == pytest.approx(11.5)
    assert vals["K低"] == pytest.approx(11.5)
    assert vals["K量"] == pytest.approx(100.0)
    assert vals["K额"] == pytest.approx(100000.0)
