from __future__ import annotations

import pytest

from tradedag.formula.models import (
    CompareCondition,
    Comparison,
    ConditionGroup,
    ConstantValue,
    ExpressionValue,
    FieldRefValue,
    SetStatValue,
)
from tradedag.kernel.types import Rejected, Security
from tradedag.workflow.graph import analyze, unit_ids
from tradedag.workflow.models import (
    ComputedField,
    ComputeNode,
    Edge,
    Graph,
    ManualSchedule,
    Node,
    PositionsNode,
    RouteNode,
    RouteRule,
    SecuritiesNode,
    SetNode,
    SortNode,
    SortTerm,
    TakeNode,
    TriggerNode,
)

SEC_A = Security("SH", "600519", "贵州茅台")
SEC_B = Security("SZ", "000001", "平安银行")


def _trigger(node_id: str = "trg") -> Node:
    return Node(node_id, 0, 0, True, TriggerNode("trigger", "入口", ManualSchedule("manual")))


def _securities(node_id: str = "src") -> Node:
    return Node(node_id, 100, 0, True, SecuritiesNode("securities", (SEC_A, SEC_B)))


def _start(src: str, dst: str) -> Edge:
    return Edge(f"e-{src}-{dst}", src, "start", dst, "start", "start")


def _data(src: str, dst: str, src_port: str = "out", dst_port: str = "in") -> Edge:
    return Edge(f"e-{src}-{src_port}-{dst}-{dst_port}", src, src_port, dst, dst_port, "data")


def test_set_stat_value_graph_validation_covers_all_eight_stats_and_invalid_shapes() -> None:
    up_cond = ConditionGroup(
        "all",
        (CompareCondition(FieldRefValue("market", "change_rate"), Comparison("gt", ConstantValue(0.0))),),
    )
    score_ref = FieldRefValue("computed", "score")
    compute = Node(
        "comp",
        200,
        0,
        True,
        ComputeNode(
            "compute",
            (
                ComputedField("score", FieldRefValue("market", "last")),
                ComputedField("cnt", SetStatValue("count")),
                ComputedField("up_cnt", SetStatValue("match_count", condition=up_cond)),
                ComputedField("up_ratio", SetStatValue("match_ratio", condition=up_cond), unit="percent"),
                ComputedField("sum_s", SetStatValue("sum", target=score_ref)),
                ComputedField("avg_s", SetStatValue("avg", target=score_ref)),
                ComputedField("max_s", SetStatValue("max", target=score_ref)),
                ComputedField("min_s", SetStatValue("min", target=score_ref)),
                ComputedField("weight", SetStatValue("share_of_sum", target=score_ref), unit="percent"),
            ),
        ),
    )
    graph = Graph((_trigger(), _securities(), compute), (_start("trg", "src"), _data("src", "comp")))
    steps = analyze(graph)
    assert any(s.node.node_id == "comp" for s in steps)

    bad_specs = [
        SetStatValue("count", target=FieldRefValue("market", "last")),
        SetStatValue("count", condition=up_cond),
        SetStatValue("match_ratio"),
        SetStatValue("match_count", target=FieldRefValue("market", "last")),
        SetStatValue("avg"),
        SetStatValue("share_of_sum", condition=up_cond),
    ]
    for idx, bad in enumerate(bad_specs):
        bad_node = Node("comp", 200, 0, True, ComputeNode("compute", (ComputedField(f"f{idx}", bad),)))
        bad_graph = Graph((_trigger(), _securities(), bad_node), (_start("trg", "src"), _data("src", "comp")))
        with pytest.raises(Rejected) as exc_info:
            analyze(bad_graph)
        assert exc_info.value.problem.node_id == "comp"


def test_sort_node_top_n_and_multi_unit_field_validation_and_set_clears_order() -> None:
    base_sort = SortNode("sort", "lexicographic", (SortTerm(value=FieldRefValue("market", "amount")),), top_n=3)
    ok_graph = Graph(
        (_trigger(), _securities(), Node("s1", 200, 0, True, base_sort)),
        (_start("trg", "src"), _data("src", "s1")),
    )
    analyze(ok_graph)

    neg_sort = SortNode("sort", "lexicographic", (SortTerm(value=FieldRefValue("market", "amount")),), top_n=-1)
    with pytest.raises(Rejected) as exc_neg:
        analyze(
            Graph(
                (_trigger(), _securities(), Node("s1", 200, 0, True, neg_sort)),
                (_start("trg", "src"), _data("src", "s1")),
            )
        )
    assert exc_neg.value.problem.field == "top_n"

    pos_multi = Node("pos", 100, 0, True, PositionsNode("positions", ("u1", "u2")))
    unscoped_field_sort = Node(
        "s_bad",
        200,
        0,
        True,
        SortNode("sort", "lexicographic", (SortTerm(value=FieldRefValue("position", "shares", unit_scope="current")),)),
    )
    with pytest.raises(Rejected) as exc_multi_field:
        analyze(Graph((_trigger(), pos_multi, unscoped_field_sort), (_start("trg", "pos"), _data("pos", "s_bad"))))
    assert exc_multi_field.value.problem.node_id == "s_bad"

    unscoped_expr_sort = Node(
        "s_bad_expr",
        200,
        0,
        True,
        SortNode("sort", "lexicographic", (SortTerm(value=ExpressionValue("持仓股数")),)),
    )
    with pytest.raises(Rejected) as exc_multi_expr:
        analyze(Graph((_trigger(), pos_multi, unscoped_expr_sort), (_start("trg", "pos"), _data("pos", "s_bad_expr"))))
    assert exc_multi_expr.value.problem.node_id == "s_bad_expr"

    fixed_unit_sort = Node(
        "s_ok_fixed",
        200,
        0,
        True,
        SortNode(
            "sort",
            "lexicographic",
            (SortTerm(value=FieldRefValue("position", "shares", unit_scope="fixed", unit_id="u1")),),
        ),
    )
    analyze(Graph((_trigger(), pos_multi, fixed_unit_sort), (_start("trg", "pos"), _data("pos", "s_ok_fixed"))))
    assert unit_ids(fixed_unit_sort.config) == ("u1",)

    agg_compute = Node(
        "agg",
        150,
        0,
        True,
        ComputeNode(
            "compute",
            (
                ComputedField("u1_sh", FieldRefValue("position", "shares", unit_scope="fixed", unit_id="u1")),
                ComputedField("u2_sh", FieldRefValue("position", "shares", unit_scope="fixed", unit_id="u2")),
                ComputedField("total_sh", ExpressionValue("u1_sh + u2_sh")),
            ),
        ),
    )
    agg_sort = Node(
        "s_ok_agg",
        250,
        0,
        True,
        SortNode("sort", "lexicographic", (SortTerm(value=FieldRefValue("computed", "total_sh")),)),
    )
    analyze(
        Graph(
            (_trigger(), pos_multi, agg_compute, agg_sort),
            (_start("trg", "pos"), _data("pos", "agg"), _data("agg", "s_ok_agg")),
        )
    )
    assert set(unit_ids(agg_compute.config)) == {"u1", "u2"}

    s1 = Node(
        "s1", 200, 0, True, SortNode("sort", "lexicographic", (SortTerm(value=FieldRefValue("market", "amount")),))
    )
    s2 = Node("s2", 200, 100, True, SecuritiesNode("securities", (SEC_B,)))
    union = Node("u", 300, 0, True, SetNode("set", "union"))
    bad_route = Node(
        "r",
        400,
        0,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "top",
                    "前二",
                    ConditionGroup(
                        "all", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantValue(2.0))),)
                    ),
                ),
            ),
        ),
    )
    with pytest.raises(Rejected) as exc_rank:
        analyze(
            Graph(
                (_trigger(), _securities(), s1, s2, union, bad_route),
                (
                    _start("trg", "src"),
                    _start("trg", "s2"),
                    _data("src", "s1"),
                    _data("s1", "u"),
                    _data("s2", "u"),
                    _data("u", "r"),
                ),
            )
        )
    assert exc_rank.value.problem.node_id == "r"

    take = Node("t", 300, 0, True, TakeNode("take", 2))
    ok_route = Node(
        "r_ok",
        400,
        0,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "top",
                    "前二",
                    ConditionGroup(
                        "all", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantValue(2.0))),)
                    ),
                ),
            ),
        ),
    )
    analyze(
        Graph(
            (_trigger(), _securities(), s1, take, ok_route),
            (_start("trg", "src"), _data("src", "s1"), _data("s1", "t"), _data("t", "r_ok")),
        )
    )


def _quote(sec: Security, last: float | None, prev: float = 10.0, *, problems: tuple = ()) -> object:
    from datetime import datetime
    from decimal import Decimal

    from tradedag_sdk.data import Quote, Stamp

    from tradedag.kernel.types import BEIJING

    now = datetime(2026, 11, 20, 14, 0, tzinfo=BEIJING)
    stamp = Stamp("in-1", now, now, now.date(), "test")
    rate = Decimal(str(last)) / Decimal(str(prev)) - 1 if last is not None and prev else None
    return Quote(
        sec,
        stamp,
        Decimal(str(last)) if last is not None else None,
        Decimal(str(prev)),
        Decimal(str(prev)),
        rate,
        (),
        (),
        None,
        high=Decimal(str(max(last, prev))) if last is not None else None,
        low=Decimal(str(min(last, prev))) if last is not None else None,
        volume_shares=Decimal(10000),
        amount=Decimal(str(last * 10000)) if last is not None else None,
        problems=problems,
    )


def _mock_service(quotes: dict[Security, object]):
    from datetime import datetime
    from unittest.mock import Mock

    from tradedag.kernel.types import BEIJING, Problem

    now = datetime(2026, 11, 20, 14, 0, tzinfo=BEIJING)
    svc = Mock()
    svc.clock.now.return_value = now
    svc.market.cached_name.side_effect = lambda sec: sec.name

    def quote_many(secs, _deadline, *, fields=()):
        del fields
        out = {}
        for sec in secs:
            item = quotes.get(sec)
            if item is None:
                out[sec] = Problem("missing_input", f"{sec.code} 缺失行情", subject=sec)
            else:
                out[sec] = item
        return out

    svc.market.quote_many.side_effect = quote_many
    return svc


def test_set_stat_runtime_all_stats_empty_zero_denom_and_public_failure() -> None:
    from datetime import datetime, timedelta

    from tradedag.kernel.types import BEIJING, Problem
    from tradedag.workflow.models import ComputedValue, Member
    from tradedag.workflow.nodes.common import Evidence, RoundCache
    from tradedag.workflow.nodes.compute import calculate_compute_detailed

    sec_c = Security("SH", "600036", "招商银行")
    sec_d = Security("SZ", "000002", "万科A")
    sec_e = Security("SH", "601318", "中国平安")
    now = datetime(2026, 11, 20, 14, 0, tzinfo=BEIJING)
    svc = _mock_service(
        {
            SEC_A: _quote(SEC_A, 10.3, 10.0),
            SEC_B: _quote(SEC_B, 10.2, 10.0),
            sec_c: _quote(sec_c, 10.1, 10.0),
            sec_d: _quote(sec_d, 9.9, 10.0),
        }
    )

    def _member_with_score(sec: Security, score: float | None) -> Member:
        cfs = (
            (ComputedValue("up", "上游", "score", score, "number", now),)
            if score is not None
            else (ComputedValue("up", "上游", "score", None, "number", now, Problem("missing_input", "无分")),)
        )
        return Member(sec, (), (), None, None, None, None, computed_fields=cfs)

    rows = (
        _member_with_score(SEC_A, 60.0),
        _member_with_score(SEC_B, 30.0),
        _member_with_score(sec_c, 10.0),
        _member_with_score(sec_d, None),
        _member_with_score(sec_e, None),
    )
    up_cond = ConditionGroup(
        "all",
        (CompareCondition(FieldRefValue("market", "change_rate"), Comparison("gt", ConstantValue(0.0))),),
    )
    score_ref = FieldRefValue("computed", "score")
    cfg = ComputeNode(
        "compute",
        (
            ComputedField("cnt", SetStatValue("count")),
            ComputedField("up_cnt", SetStatValue("match_count", condition=up_cond)),
            ComputedField("up_ratio", SetStatValue("match_ratio", condition=up_cond), unit="percent"),
            ComputedField("sum_s", SetStatValue("sum", target=score_ref)),
            ComputedField("avg_s", SetStatValue("avg", target=score_ref)),
            ComputedField("max_s", SetStatValue("max", target=score_ref)),
            ComputedField("min_s", SetStatValue("min", target=score_ref)),
            ComputedField("weight", SetStatValue("share_of_sum", target=score_ref), unit="percent"),
            ComputedField("budget", ExpressionValue("weight * 10000"), unit="yuan"),
        ),
    )

    calc = calculate_compute_detailed(
        svc,
        "c1",
        "集合统计",
        cfg,
        rows,
        {},
        RoundCache(),
        Evidence(now + timedelta(minutes=1)),
        60,
        lambda: None,
    )
    by_sec = {m.security: {cv.name: cv for cv in m.computed_fields if cv.source_node_id == "c1"} for m in calc.members}
    stats_by_label = {s.label: s for s in calc.set_stats}

    assert stats_by_label["cnt"].value == pytest.approx(5.0)
    assert (stats_by_label["cnt"].valid_count, stats_by_label["cnt"].missing_count) == (5, 0)
    assert stats_by_label["up_cnt"].value == pytest.approx(3.0)
    assert (stats_by_label["up_cnt"].valid_count, stats_by_label["up_cnt"].missing_count) == (4, 1)
    assert stats_by_label["up_ratio"].value == pytest.approx(0.75)
    assert (stats_by_label["up_ratio"].valid_count, stats_by_label["up_ratio"].missing_count) == (4, 1)
    assert stats_by_label["up_ratio"].denominator == pytest.approx(4.0)
    assert stats_by_label["sum_s"].value == pytest.approx(100.0)
    assert (stats_by_label["sum_s"].valid_count, stats_by_label["sum_s"].missing_count) == (3, 2)
    assert stats_by_label["avg_s"].value == pytest.approx(100.0 / 3.0)
    assert stats_by_label["max_s"].value == pytest.approx(60.0)
    assert stats_by_label["min_s"].value == pytest.approx(10.0)
    assert stats_by_label["weight"].denominator == pytest.approx(100.0)
    assert (stats_by_label["weight"].valid_count, stats_by_label["weight"].missing_count) == (3, 2)

    assert by_sec[SEC_A]["up_ratio"].value == pytest.approx(0.75)
    up_summary = by_sec[SEC_A]["up_ratio"].stat_summary
    assert up_summary is not None
    assert up_summary.valid_count == 4
    assert by_sec[SEC_A]["weight"].value == pytest.approx(0.6)
    assert by_sec[SEC_B]["weight"].value == pytest.approx(0.3)
    assert by_sec[sec_c]["weight"].value == pytest.approx(0.1)
    assert by_sec[sec_d]["weight"].value is None and by_sec[sec_d]["weight"].problem is not None
    assert by_sec[SEC_A]["budget"].value == pytest.approx(6000.0)
    assert by_sec[SEC_B]["budget"].value == pytest.approx(3000.0)
    assert by_sec[sec_c]["budget"].value == pytest.approx(1000.0)

    empty_calc = calculate_compute_detailed(
        svc, "c1", "空集", cfg, (), {}, RoundCache(), Evidence(now + timedelta(minutes=1)), 60, lambda: None
    )
    empty_stats = {s.label: s for s in empty_calc.set_stats}
    assert empty_stats["cnt"].value == pytest.approx(0.0) and empty_stats["cnt"].problem is None
    assert empty_stats["up_cnt"].value == pytest.approx(0.0) and empty_stats["up_cnt"].problem is None
    assert empty_stats["up_ratio"].value is None and empty_stats["up_ratio"].problem is not None
    assert empty_stats["avg_s"].value is None and empty_stats["avg_s"].problem is not None
    assert empty_stats["sum_s"].value is None and empty_stats["sum_s"].problem is not None
    assert empty_stats["weight"].value is None and empty_stats["weight"].problem is not None

    zero_rows = (_member_with_score(SEC_A, 0.0), _member_with_score(SEC_B, 0.0))
    zero_calc = calculate_compute_detailed(
        svc,
        "c1",
        "零总和",
        ComputeNode("compute", (ComputedField("w", SetStatValue("share_of_sum", target=score_ref)),)),
        zero_rows,
        {},
        RoundCache(),
        Evidence(now + timedelta(minutes=1)),
        60,
        lambda: None,
    )
    assert zero_calc.set_stats[0].value is None
    assert zero_calc.set_stats[0].problem is not None
    assert zero_calc.set_stats[0].problem.code == "division_by_zero"

    fail_svc = _mock_service({})
    fail_svc.market.quote_many.side_effect = Rejected(Problem("read_failed", "行情源不可用"))
    with pytest.raises(Rejected) as exc_pub:
        calculate_compute_detailed(
            fail_svc,
            "c1",
            "公共故障",
            ComputeNode("compute", (ComputedField("up_ratio", SetStatValue("match_ratio", condition=up_cond)),)),
            rows[:2],
            {},
            RoundCache(),
            Evidence(now + timedelta(minutes=1)),
            60,
            lambda: None,
        )
    assert exc_pub.value.problem.code == "read_failed"


def test_sort_runtime_top_n_skips_unknowns_and_blocks_when_all_incomputable() -> None:
    from datetime import datetime, timedelta

    from tradedag.kernel.types import BEIJING
    from tradedag.workflow.models import Member
    from tradedag.workflow.nodes.common import Evidence, RoundCache
    from tradedag.workflow.nodes.transform import calculate_sort

    sec_c = Security("SH", "600036", "招商银行")
    sec_d = Security("SZ", "000002", "万科A")
    now = datetime(2026, 11, 20, 14, 0, tzinfo=BEIJING)
    svc = _mock_service(
        {
            SEC_A: _quote(SEC_A, 10.0),
            SEC_B: _quote(SEC_B, 30.0),
            sec_c: _quote(sec_c, 20.0),
        }
    )
    rows = tuple(Member(s, (), (), None, None, None, None) for s in (SEC_A, SEC_B, sec_c, sec_d))
    sort_cfg = SortNode(
        "sort",
        "lexicographic",
        (SortTerm(value=FieldRefValue("market", "last"), direction="descending"),),
        top_n=2,
    )
    res = calculate_sort(
        svc, "s1", sort_cfg, rows, {}, RoundCache(), Evidence(now + timedelta(minutes=1)), 60, lambda: None
    )
    delivered = [m for m in res.members if m.problem is None]
    skipped = [m for m in res.members if m.problem is not None]
    assert not res.all_incomputable
    assert [(m.security, m.rank, m.score) for m in delivered] == [(SEC_B, 1, 30.0), (sec_c, 2, 20.0)]
    assert [m.security for m in skipped] == [sec_d]

    multi_term_cfg = SortNode(
        "sort",
        "lexicographic",
        (
            SortTerm(value=FieldRefValue("market", "last"), direction="descending"),
            SortTerm(value=FieldRefValue("market", "amount"), direction="descending"),
        ),
        top_n=2,
    )
    res_multi = calculate_sort(
        svc, "s2", multi_term_cfg, rows, {}, RoundCache(), Evidence(now + timedelta(minutes=1)), 60, lambda: None
    )
    delivered_multi = [m for m in res_multi.members if m.problem is None]
    skipped_multi = [m for m in res_multi.members if m.problem is not None]
    assert not res_multi.all_incomputable
    assert [(m.security, m.rank, m.score) for m in delivered_multi] == [(SEC_B, 1, None), (sec_c, 2, None)]
    assert [m.security for m in skipped_multi] == [sec_d]

    all_miss_svc = _mock_service({})
    res_block = calculate_sort(
        all_miss_svc, "s1", sort_cfg, rows[:2], {}, RoundCache(), Evidence(now + timedelta(minutes=1)), 60, lambda: None
    )
    assert res_block.all_incomputable
    assert all(m.problem is not None for m in res_block.members)
