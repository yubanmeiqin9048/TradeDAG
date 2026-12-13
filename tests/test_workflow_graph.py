from dataclasses import replace

import pytest

import contracts.workflows as wf_contracts
from api.workflows import node_types
from contracts.common import Rejected
from contracts.data import InputSpec
from contracts.formulas import FormulaUse
from contracts.workflows import (
    BuyNode,
    Comparison,
    ConditionGroup,
    Edge,
    FormulaCondition,
    Graph,
    ManualSchedule,
    Node,
    PortDescriptor,
    PositionsNode,
    Pricing,
    RouteNode,
    RouteRule,
    ScalarCondition,
    SellNode,
    SetNode,
    SortNode,
    SortTerm,
    SourceNode,
    TakeNode,
    TradeRule,
    TriggerNode,
    Workflow,
    node_ports,
)
from scheduler.graph import analyze, revision_impact, uses

SRC = SourceNode("source", "niulai", "s")
POS = PositionsNode("positions", ("unit",))
RULE = TradeRule(1, Pricing("ask", rank=1))
VALUE = FormulaUse("f", ("out",), {}, InputSpec("day", "none", False, 1))
SORT = SortNode("sort", "single", (SortTerm(VALUE, "descending", 1),))
JOIN = SetNode("set", "union")
DIFF = SetNode("set", "difference")
KEEP = TakeNode("take", 1)
TRG = TriggerNode("trigger", "早盘", ManualSchedule("manual"))


def test_node_ports_declares_unified_port_contract_for_all_node_kinds():
    assert node_ports(TRG) == (PortDescriptor("start", "out", "start", "启动", (), min_edges=1, max_edges=None),)
    assert node_ports(SRC) == (
        PortDescriptor("start", "in", "start", "启动", (), min_edges=0, max_edges=None),
        PortDescriptor("out", "out", "data", "候选输出", ("candidate",), min_edges=0, max_edges=None),
    )
    assert node_ports(POS) == (
        PortDescriptor("start", "in", "start", "启动", (), min_edges=0, max_edges=None),
        PortDescriptor("out", "out", "data", "持仓输出", ("position",), min_edges=0, max_edges=None),
    )
    assert [p.port_id for p in node_ports(JOIN)] == ["in", "out"]
    assert node_ports(DIFF) == (
        PortDescriptor("minuend", "in", "data", "被减数", ("candidate", "position"), min_edges=1, max_edges=1),
        PortDescriptor("subtrahend", "in", "data", "减数", ("candidate", "position"), min_edges=1, max_edges=None),
        PortDescriptor("out", "out", "data", "输出", ("candidate", "position"), min_edges=0, max_edges=None),
    )
    route_cfg = RouteNode("route", (RouteRule("rule-1", "满足", ConditionGroup("all", ())),))
    assert route_cfg.show_incomputable is False
    assert node_ports(route_cfg) == (
        PortDescriptor("in", "in", "data", "输入", ("candidate", "position"), min_edges=1, max_edges=1),
        PortDescriptor(
            "rule-1", "out", "data", "满足", ("candidate", "position"), min_edges=0, max_edges=None, dynamic=True
        ),
        PortDescriptor(
            "other", "out", "data", "其他", ("candidate", "position"), min_edges=0, max_edges=None, dynamic=False
        ),
        PortDescriptor(
            "incomputable",
            "out",
            "data",
            "不可计算",
            ("candidate", "position"),
            min_edges=0,
            max_edges=None,
            dynamic=False,
        ),
    )
    assert not hasattr(wf_contracts, "FilterNode")
    palette = node_types()
    assert all(item.kind != "filter" for item in palette)
    route_type = next(item for item in palette if item.kind == "route")
    assert route_type.name == "条件分流"
    assert [port.port_id for port in route_type.ports] == ["in", "rule-1", "other", "incomputable"]
    assert node_ports(BuyNode("buy", "unit", RULE)) == (
        PortDescriptor("in", "in", "data", "候选输入", ("candidate",), min_edges=1, max_edges=1),
    )
    assert node_ports(SellNode("sell", RULE)) == (
        PortDescriptor("in", "in", "data", "持仓输入", ("position",), min_edges=1, max_edges=1),
    )


@pytest.mark.parametrize(
    ("configs", "connections", "node", "edge"),
    [
        ((SRC, POS, JOIN), ((0, "out", 2, "in"), (1, "out", 2, "in")), "2", None),
        ((SRC, SellNode("sell", RULE)), ((0, "out", 1, "in"),), "1", "e0"),
        ((POS, BuyNode("buy", "unit", RULE)), ((0, "out", 1, "in"),), "1", "e0"),
        ((SRC, BuyNode("buy", "unit", RULE), KEEP), ((0, "out", 1, "in"), (1, "out", 2, "in")), "1", "e1"),
        ((KEEP, KEEP), ((0, "out", 1, "in"), (1, "out", 0, "in")), "0", None),
        ((SRC, KEEP), ((0, "out", 1, "in"), (0, "out", 1, "in")), None, "e1"),
        ((SRC, KEEP), ((0, "out", 2, "in"),), None, "e0"),
        ((SRC, KEEP, SORT), ((0, "out", 1, "in"), (0, "out", 2, "in"), (1, "out", 2, "in")), "2", None),
        ((SRC, SRC, DIFF), ((0, "out", 2, "subtrahend"), (1, "out", 2, "subtrahend")), "2", None),
        ((SRC, SRC, DIFF), ((0, "out", 2, "minuend"), (1, "out", 2, "minuend")), "2", None),
        ((PositionsNode("positions", ()),), (), "0", None),
        (
            (
                SRC,
                SORT,
                SRC,
                JOIN,
                RouteNode(
                    "route",
                    (
                        RouteRule(
                            "rule-1",
                            "满足",
                            ConditionGroup("all", (ScalarCondition("score", Comparison("gt", 0, None)),)),
                        ),
                    ),
                ),
            ),
            ((0, "out", 1, "in"), (1, "out", 3, "in"), (2, "out", 3, "in"), (3, "out", 4, "in")),
            "4",
            None,
        ),
        ((SRC, SortNode("sort", "weighted", (SortTerm(VALUE, "ascending", 0),))), ((0, "out", 1, "in"),), "1", None),
        ((SRC, SortNode("sort", "weighted", (SortTerm(VALUE, "ascending", -1),))), ((0, "out", 1, "in"),), "1", None),
        ((SRC, TakeNode("take", -1)), ((0, "out", 1, "in"),), "1", None),
    ],
)
def test_graph_rejects_invalid_configuration_at_its_origin(configs, connections, node, edge):
    g = Graph(
        tuple(Node(str(i), 0, 0, True, c) for i, c in enumerate(configs)),
        tuple(Edge(f"e{i}", str(a), sp, str(b), tp, "data") for i, (a, sp, b, tp) in enumerate(connections)),
    )
    with pytest.raises(Rejected) as caught:
        analyze(g)
    assert (caught.value.problem.node_id, caught.value.problem.edge_id) == (node, edge) and caught.value.problem.field


@pytest.mark.parametrize(
    ("bad_edge", "expected_node", "expected_port", "expected_field"),
    [
        (Edge("e0", "src", "missing_out", "keep", "in", "data"), "src", "missing_out", "source_port_id"),
        (Edge("e0", "src", "out", "keep", "missing_in", "data"), "keep", "missing_in", "target_port_id"),
        (Edge("e0", "keep", "in", "keep2", "in", "data"), "keep", "in", "source_port_id"),
        (Edge("e0", "src", "out", "keep", "out", "data"), "keep", "out", "target_port_id"),
        (Edge("e0", "trg", "start", "src", "start", "data"), "src", "start", "edges"),
        (Edge("e0", "src", "out", "keep", "in", "start"), "keep", "in", "edges"),
    ],
)
def test_graph_rejects_invalid_port_identity_direction_and_edge_kind(
    bad_edge, expected_node, expected_port, expected_field
):
    g = Graph(
        (
            Node("trg", 0, 0, True, TRG),
            Node("src", 0, 0, True, SRC),
            Node("keep", 0, 0, True, KEEP),
            Node("keep2", 0, 0, True, KEEP),
        ),
        (bad_edge,),
    )
    with pytest.raises(Rejected) as caught:
        analyze(g)
    p = caught.value.problem
    assert (p.edge_id, p.node_id, p.port_id, p.field) == ("e0", expected_node, expected_port, expected_field)


def test_graph_allows_multiple_edges_between_same_nodes_when_ports_differ():
    g = Graph(
        (Node("src", 0, 0, True, SRC), Node("diff", 0, 0, True, DIFF)),
        (
            Edge("e1", "src", "out", "diff", "minuend", "data"),
            Edge("e2", "src", "out", "diff", "subtrahend", "data"),
        ),
    )
    steps = analyze(g)
    diff_step = next(s for s in steps if s.node.node_id == "diff")
    assert [(inp.source_node_id, inp.source_port_id, inp.target_port_id) for inp in diff_step.inputs] == [
        ("src", "out", "minuend"),
        ("src", "out", "subtrahend"),
    ]


def test_graph_rejects_cross_entry_join_with_edge_and_port_location():
    g = Graph(
        (
            Node("t1", 0, 0, True, TRG),
            Node("t2", 0, 0, True, TriggerNode("trigger", "午盘", ManualSchedule("manual"))),
            Node("a", 0, 0, True, SRC),
            Node("b", 0, 0, True, SRC),
            Node("diff", 0, 0, True, DIFF),
        ),
        (
            Edge("s1", "t1", "start", "a", "start", "start"),
            Edge("s2", "t2", "start", "b", "start", "start"),
            Edge("d1", "a", "out", "diff", "minuend", "data"),
            Edge("d2", "b", "out", "diff", "subtrahend", "data"),
        ),
    )
    with pytest.raises(Rejected) as caught:
        analyze(g)
    p = caught.value.problem
    assert (p.entry_id, p.node_id, p.edge_id, p.port_id) == ("t1", "diff", "d2", "subtrahend")


def test_revision_impact_tracks_port_role_changes_independent_of_edge_order():
    wf = Workflow("w1", "差集策略", "r1", True, False, False)
    nodes = (
        Node("t1", 0, 0, True, TRG),
        Node("a", 0, 0, True, SRC),
        Node("b", 0, 0, True, SRC),
        Node("diff", 0, 0, True, DIFF),
    )
    starts = (
        Edge("s1", "t1", "start", "a", "start", "start"),
        Edge("s2", "t1", "start", "b", "start", "start"),
    )
    g1 = Graph(
        nodes,
        starts
        + (
            Edge("d1", "a", "out", "diff", "minuend", "data"),
            Edge("d2", "b", "out", "diff", "subtrahend", "data"),
        ),
    )
    g_reordered = Graph(
        nodes,
        starts
        + (
            Edge("d2-new", "b", "out", "diff", "subtrahend", "data"),
            Edge("d1-new", "a", "out", "diff", "minuend", "data"),
        ),
    )
    g_swapped = Graph(
        nodes,
        starts
        + (
            Edge("d1", "b", "out", "diff", "minuend", "data"),
            Edge("d2", "a", "out", "diff", "subtrahend", "data"),
        ),
    )
    assert revision_impact(wf, g1, g_reordered, analyze(g_reordered)) == ()
    impacts = revision_impact(wf, g1, g_swapped, analyze(g_swapped))
    assert [(i.entry_id, i.change) for i in impacts] == [("t1", "updated")]


def test_take_zero_is_a_valid_empty_selection():
    g = Graph(
        (Node("0", 0, 0, True, SRC), Node("1", 0, 0, True, TakeNode("take", 0))),
        (Edge("e0", "0", "out", "1", "in", "data"),),
    )
    analyze(g)


@pytest.mark.parametrize(
    "comparisons",
    [
        {},
        {"甲": Comparison("gt", 0)},
        {"甲": Comparison("gt", 0), "乙": Comparison("le", 1), "未选": Comparison("eq", 1)},
        {"甲": Comparison("gt", 0), "乙": Comparison("between", 2, 1)},
        {"甲": Comparison("gt", 0), "乙": Comparison("le", float("nan"))},
        {"甲": Comparison("gt", 0), "乙": Comparison("gt", 1, 2)},
    ],
)
def test_each_selected_output_requires_its_own_valid_comparison(comparisons):
    use = replace(VALUE, outputs=("甲", "乙"))
    config = RouteNode(
        "route",
        (RouteRule("rule-1", "满足", ConditionGroup("all", (FormulaCondition(use, comparisons, "all"),))),),
    )
    graph = Graph(
        (Node("src", 0, 0, True, SRC), Node("route", 0, 0, True, config)),
        (Edge("e", "src", "out", "route", "in", "data"),),
    )
    with pytest.raises(Rejected) as caught:
        analyze(graph)
    assert (caught.value.problem.node_id, caught.value.problem.field) == ("route", "comparisons")


def test_filter_only_formula_uses_no_comparisons():
    use = replace(VALUE, outputs=())
    condition = FormulaCondition(use, {}, "all")
    rule = RouteRule("rule-1", "满足", ConditionGroup("all", (condition,)))
    config = RouteNode("route", (rule,))
    graph = Graph(
        (Node("src", 0, 0, True, SRC), Node("route", 0, 0, True, config)),
        (Edge("e", "src", "out", "route", "in", "data"),),
    )
    steps = analyze(graph)
    route_step = next(s for s in steps if s.node.node_id == "route")
    assert [p.port.port_id for p in route_step.output_ports] == ["rule-1", "other", "incomputable"]
    for bad in (replace(condition, comparisons={"允许": Comparison("eq", 1)}), replace(condition, combine="any")):
        node = replace(
            graph.nodes[1],
            config=RouteNode("route", (replace(rule, condition=ConditionGroup("all", (bad,))),)),
        )
        with pytest.raises(Rejected) as caught:
            analyze(replace(graph, nodes=(graph.nodes[0], node)))
        assert caught.value.problem.node_id == "route"


@pytest.mark.parametrize(
    ("rules", "expected_field"),
    [
        ((), "rules"),
        (
            (
                RouteRule(
                    "rule-1",
                    "不可计算",
                    ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),)),
                ),
            ),
            "rules",
        ),
        (
            (
                RouteRule(
                    "other", "冲突", ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),))
                ),
            ),
            "ports",
        ),
        (
            (
                RouteRule(
                    "incomputable",
                    "保留",
                    ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),)),
                ),
            ),
            "ports",
        ),
        (
            (
                RouteRule(
                    "", "空端口", ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),))
                ),
            ),
            "ports",
        ),
        (
            (
                RouteRule(
                    "rule-1",
                    "   ",
                    ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),)),
                ),
            ),
            "rules",
        ),
        (
            (
                RouteRule(
                    "rule-1",
                    "其他",
                    ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),)),
                ),
            ),
            "rules",
        ),
        (
            (
                RouteRule(
                    "rule-1", "同档", ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),))
                ),
                RouteRule(
                    "rule-2", "同档", ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),))
                ),
            ),
            "rules",
        ),
        (
            (
                RouteRule(
                    "rule-1", "一档", ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),))
                ),
                RouteRule(
                    "rule-1", "二档", ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),))
                ),
            ),
            "ports",
        ),
        ((RouteRule("rule-1", "无条件", ConditionGroup("all", ())),), "conditions"),
        (
            (
                RouteRule(
                    "rule-1",
                    "空子组",
                    ConditionGroup(
                        "all",
                        (
                            FormulaCondition(replace(VALUE, outputs=()), {}, "all"),
                            ConditionGroup("any", ()),
                        ),
                    ),
                ),
            ),
            "conditions",
        ),
    ],
)
def test_route_node_validates_rules_ports_and_unique_names(rules, expected_field):
    graph = Graph(
        (Node("src", 0, 0, True, SRC), Node("route", 0, 0, True, RouteNode("route", rules))),
        (Edge("e", "src", "out", "route", "in", "data"),),
    )
    with pytest.raises(Rejected) as caught:
        analyze(graph)
    assert (caught.value.problem.node_id, caught.value.problem.field) == ("route", expected_field)


def test_nested_condition_group_validates_recursively_and_extracts_uses_in_order():
    use_a = replace(VALUE, formula_id="fa")
    use_b = replace(VALUE, formula_id="fb")
    use_c = replace(VALUE, formula_id="fc")
    nested = ConditionGroup(
        "all",
        (
            FormulaCondition(use_a, {"out": Comparison("gt", 0)}, "all"),
            ConditionGroup(
                "any",
                (
                    FormulaCondition(use_b, {"out": Comparison("ge", 1)}, "all"),
                    ConditionGroup("all", (FormulaCondition(use_c, {"out": Comparison("le", 5)}, "all"),)),
                ),
            ),
        ),
    )
    config = RouteNode("route", (RouteRule("rule-1", "嵌套", nested),))
    assert uses(config) == (use_a, use_b, use_c)
    graph = Graph(
        (Node("src", 0, 0, True, SRC), Node("route", 0, 0, True, config)),
        (Edge("e", "src", "out", "route", "in", "data"),),
    )
    assert len(analyze(graph)) == 2

    # 嵌套子组中引用不可用排序依据和非法区间均被静态拒绝
    bad_scalar = ConditionGroup(
        "all",
        (ConditionGroup("any", (ScalarCondition("rank", Comparison("le", 5)),)),),
    )
    with pytest.raises(Rejected) as caught_scalar:
        analyze(
            Graph(
                (
                    Node("src", 0, 0, True, SRC),
                    Node("route", 0, 0, True, RouteNode("route", (RouteRule("rule-1", "名次", bad_scalar),))),
                ),
                (Edge("e", "src", "out", "route", "in", "data"),),
            )
        )
    assert (caught_scalar.value.problem.node_id, caught_scalar.value.problem.field) == ("route", "value")

    bad_range = ConditionGroup(
        "all",
        (ConditionGroup("any", (FormulaCondition(use_a, {"out": Comparison("between", 10, 5)}, "all"),)),),
    )
    with pytest.raises(Rejected) as caught_range:
        analyze(
            Graph(
                (
                    Node("src", 0, 0, True, SRC),
                    Node("route", 0, 0, True, RouteNode("route", (RouteRule("rule-1", "区间", bad_range),))),
                ),
                (Edge("e", "src", "out", "route", "in", "data"),),
            )
        )
    assert (caught_range.value.problem.node_id, caught_range.value.problem.field) == ("route", "comparisons")


@pytest.mark.parametrize("outputs", [(), ("甲", "乙")])
def test_sort_term_requires_exactly_one_output(outputs):
    config = SortNode("sort", "single", (SortTerm(replace(VALUE, outputs=outputs), "descending", 1),))
    graph = Graph(
        (Node("src", 0, 0, True, SRC), Node("sort", 0, 0, True, config)),
        (Edge("e", "src", "out", "sort", "in", "data"),),
    )
    with pytest.raises(Rejected) as caught:
        analyze(graph)
    assert caught.value.problem.node_id == "sort"


def test_connected_incomputable_port_cannot_be_hidden():
    real_rule = RouteRule(
        "rule-1", "满足", ConditionGroup("all", (FormulaCondition(VALUE, {"out": Comparison("gt", 0)}, "all"),))
    )
    graph = Graph(
        (
            Node("pos", 0, 0, True, POS),
            Node("route", 0, 0, True, RouteNode("route", (real_rule,), show_incomputable=False)),
            Node("alt", 0, 0, True, RouteNode("route", (real_rule,))),
        ),
        (
            Edge("e0", "pos", "out", "route", "in", "data"),
            Edge("e1", "route", "incomputable", "alt", "in", "data"),
        ),
    )
    with pytest.raises(Rejected) as caught:
        analyze(graph)
    assert (caught.value.problem.node_id, caught.value.problem.field, caught.value.problem.port_id) == (
        "route",
        "show_incomputable",
        "incomputable",
    )


def test_incomputable_trade_gate_rejects_definitely_illegal_paths():
    from scheduler.store import dump

    real_use = VALUE
    const_use = FormulaUse("const-f", ("out",), {}, VALUE.inputs)
    real_cond = FormulaCondition(real_use, {"out": Comparison("gt", 0)}, "all")
    const_cond = FormulaCondition(const_use, {"out": Comparison("gt", 0)}, "all")
    route_open = RouteNode(
        "route", (RouteRule("rule-1", "满足", ConditionGroup("all", (real_cond,))),), show_incomputable=True
    )
    const_route = RouteNode("route", (RouteRule("rule-1", "纯常量", ConditionGroup("all", (const_cond,))),))
    sell = SellNode("sell", RULE)
    buy = BuyNode("buy", "unit", RULE)
    const_sort = SortNode("sort", "single", (SortTerm(const_use, "descending", 1),))

    # 1. 直连卖出 / 买入
    for start_node, trade_node in ((POS, sell), (SRC, buy)):
        g = Graph(
            (Node("s", 0, 0, True, start_node), Node("r", 0, 0, True, route_open), Node("t", 0, 0, True, trade_node)),
            (Edge("e0", "s", "out", "r", "in", "data"), Edge("e1", "r", "incomputable", "t", "in", "data")),
        )
        with pytest.raises(Rejected) as caught:
            analyze(g)
        assert (caught.value.problem.node_id, caught.value.problem.edge_id) == ("t", "e1")

    # 2. 经排序 / 截取绕行交易
    for mid in (SORT, KEEP):
        g = Graph(
            (
                Node("s", 0, 0, True, POS),
                Node("r", 0, 0, True, route_open),
                Node("m", 0, 0, True, mid),
                Node("t", 0, 0, True, sell),
            ),
            (
                Edge("e0", "s", "out", "r", "in", "data"),
                Edge("e1", "r", "incomputable", "m", "in", "data"),
                Edge("e2", "m", "out", "t", "in", "data"),
            ),
        )
        with pytest.raises(Rejected) as caught:
            analyze(g)
        assert (caught.value.problem.node_id, caught.value.problem.edge_id) == ("t", "e2")

    # 3. 集合运算：双受限并集、与持仓交集、受限被减数差集均不能解除限制
    for set_cfg, edges in (
        (
            SetNode("set", "union"),
            (
                Edge("e0", "s", "out", "r1", "in", "data"),
                Edge("e1", "s", "out", "r2", "in", "data"),
                Edge("e2", "r1", "incomputable", "u", "in", "data"),
                Edge("e3", "r2", "incomputable", "u", "in", "data"),
                Edge("e4", "u", "out", "t", "in", "data"),
            ),
        ),
        (
            SetNode("set", "intersection"),
            (
                Edge("e0", "s", "out", "r1", "in", "data"),
                Edge("e1", "s", "out", "r2", "in", "data"),
                Edge("e2", "s", "out", "u", "in", "data"),
                Edge("e3", "r1", "incomputable", "u", "in", "data"),
                Edge("e4", "u", "out", "t", "in", "data"),
            ),
        ),
        (
            SetNode("set", "difference"),
            (
                Edge("e0", "s", "out", "r1", "in", "data"),
                Edge("e1", "s", "out", "r2", "in", "data"),
                Edge("e2", "r1", "incomputable", "u", "minuend", "data"),
                Edge("e3", "r2", "rule-1", "u", "subtrahend", "data"),
                Edge("e4", "u", "out", "t", "in", "data"),
            ),
        ),
    ):
        g = Graph(
            (
                Node("s", 0, 0, True, POS),
                Node("r1", 0, 0, True, route_open),
                Node("r2", 0, 0, True, route_open),
                Node("u", 0, 0, True, set_cfg),
                Node("t", 0, 0, True, sell),
            ),
            edges,
        )
        with pytest.raises(Rejected) as caught:
            analyze(g)
        assert (caught.value.problem.node_id, caught.value.problem.edge_id) == ("t", "e4")

    # 4. 纯常量条件分流（无论走规则出口还是兜底「其他」）均不能解除限制
    for port_id in ("rule-1", "other"):
        g = Graph(
            (
                Node("s", 0, 0, True, POS),
                Node("r1", 0, 0, True, route_open),
                Node("r2", 0, 0, True, const_route),
                Node("t", 0, 0, True, sell),
            ),
            (
                Edge("e0", "s", "out", "r1", "in", "data"),
                Edge("e1", "r1", "incomputable", "r2", "in", "data"),
                Edge("e2", "r2", port_id, "t", "in", "data"),
            ),
        )
        with pytest.raises(Rejected) as caught:
            analyze(g, constant_uses={dump(const_use)})
        assert (caught.value.problem.node_id, caught.value.problem.edge_id) == ("t", "e2")

    # 5. 纯常量排序后按名次分流也不能解除限制
    rank_route = RouteNode(
        "route",
        (RouteRule("rule-1", "前3", ConditionGroup("all", (ScalarCondition("rank", Comparison("le", 3)),))),),
    )
    g_const_sort = Graph(
        (
            Node("s", 0, 0, True, POS),
            Node("r1", 0, 0, True, route_open),
            Node("sort", 0, 0, True, const_sort),
            Node("r2", 0, 0, True, rank_route),
            Node("t", 0, 0, True, sell),
        ),
        (
            Edge("e0", "s", "out", "r1", "in", "data"),
            Edge("e1", "r1", "incomputable", "sort", "in", "data"),
            Edge("e2", "sort", "out", "r2", "in", "data"),
            Edge("e3", "r2", "rule-1", "t", "in", "data"),
        ),
    )
    with pytest.raises(Rejected) as caught:
        analyze(g_const_sort, constant_uses={dump(const_use)})
    assert (caught.value.problem.node_id, caught.value.problem.edge_id) == ("t", "e3")


def test_incomputable_trade_gate_allows_valid_alternative_judgments_and_mixed_union():
    real_cond = FormulaCondition(VALUE, {"out": Comparison("gt", 0)}, "all")
    route_open = RouteNode(
        "route", (RouteRule("rule-1", "满足", ConditionGroup("all", (real_cond,))),), show_incomputable=True
    )
    alt_route = RouteNode("route", (RouteRule("rule-1", "替代", ConditionGroup("all", (real_cond,))),))
    sell = SellNode("sell", RULE)

    # 1. 经独立真实条件分流的规则出口或兜底「其他」出口均可恢复交易资格
    for port_id in ("rule-1", "other"):
        g = Graph(
            (
                Node("s", 0, 0, True, POS),
                Node("r1", 0, 0, True, route_open),
                Node("r2", 0, 0, True, alt_route),
                Node("t", 0, 0, True, sell),
            ),
            (
                Edge("e0", "s", "out", "r1", "in", "data"),
                Edge("e1", "r1", "incomputable", "r2", "in", "data"),
                Edge("e2", "r2", port_id, "t", "in", "data"),
            ),
        )
        steps = {st.node.node_id: st for st in analyze(g)}
        assert steps["r1"].output_port("incomputable").trade_eligibility == "restricted"
        assert steps["r2"].output_port(port_id).trade_eligibility == "eligible"

    # 2. 正常路径与不可计算路径并集（混合路径）允许保存，交由运行时逐成员复核
    g_mixed = Graph(
        (
            Node("s", 0, 0, True, POS),
            Node("r1", 0, 0, True, route_open),
            Node("u", 0, 0, True, SetNode("set", "union")),
            Node("t", 0, 0, True, sell),
        ),
        (
            Edge("e0", "s", "out", "r1", "in", "data"),
            Edge("e1", "r1", "rule-1", "u", "in", "data"),
            Edge("e2", "r1", "incomputable", "u", "in", "data"),
            Edge("e3", "u", "out", "t", "in", "data"),
        ),
    )
    steps_mixed = {st.node.node_id: st for st in analyze(g_mixed)}
    assert steps_mixed["u"].output_port("out").trade_eligibility == "mixed"

    # 3. 真实排序后按名次分流允许恢复交易资格
    rank_route = RouteNode(
        "route",
        (RouteRule("rule-1", "前3", ConditionGroup("all", (ScalarCondition("rank", Comparison("le", 3)),))),),
    )
    g_rank = Graph(
        (
            Node("s", 0, 0, True, POS),
            Node("r1", 0, 0, True, route_open),
            Node("sort", 0, 0, True, SORT),
            Node("r2", 0, 0, True, rank_route),
            Node("t", 0, 0, True, sell),
        ),
        (
            Edge("e0", "s", "out", "r1", "in", "data"),
            Edge("e1", "r1", "incomputable", "sort", "in", "data"),
            Edge("e2", "sort", "out", "r2", "in", "data"),
            Edge("e3", "r2", "rule-1", "t", "in", "data"),
        ),
    )
    steps_rank = {st.node.node_id: st for st in analyze(g_rank)}
    assert steps_rank["sort"].output_port("out").trade_eligibility == "restricted"
    assert steps_rank["r2"].output_port("rule-1").trade_eligibility == "eligible"


def test_route_show_other_allowed_when_unconnected_but_rejected_when_connected():
    """
    兜底「其他」出口仅在未连接时可隐藏，已连接时拒绝保存。
    """
    rule = RouteRule(
        "tier-1", "高收益", ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),))
    )
    hidden_unconnected = Graph(
        (Node("src", 0, 0, True, SRC), Node("route", 0, 0, True, RouteNode("route", (rule,), show_other=False))),
        (Edge("e1", "src", "out", "route", "in", "data"),),
    )
    steps = analyze(hidden_unconnected)
    route_step = next(s for s in steps if s.node.node_id == "route")
    assert [p.port.port_id for p in route_step.output_ports] == ["tier-1", "other", "incomputable"]

    hidden_connected = Graph(
        (
            Node("src", 0, 0, True, SRC),
            Node("route", 0, 0, True, RouteNode("route", (rule,), show_other=False)),
            Node("take", 0, 0, True, TakeNode("take", 5)),
        ),
        (
            Edge("e1", "src", "out", "route", "in", "data"),
            Edge("e2", "route", "other", "take", "in", "data"),
        ),
    )
    with pytest.raises(Rejected) as caught:
        analyze(hidden_connected)
    assert (caught.value.problem.node_id, caught.value.problem.field, caught.value.problem.port_id) == (
        "route",
        "show_other",
        "other",
    )


def test_route_revision_impact_ignores_show_other_but_detects_rule_reorder():
    """
    仅切换未连接「其他」出口显隐不影响执行依据；调整规则优先级顺序必须标记入口受影响。
    """
    r1 = RouteRule(
        "tier-20", "收益率 >= 20%", ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),))
    )
    r2 = RouteRule(
        "tier-10", "收益率 >= 10%", ConditionGroup("all", (FormulaCondition(replace(VALUE, outputs=()), {}, "all"),))
    )
    base_nodes = (
        Node("trg", 0, 0, True, TRG),
        Node("src", 0, 0, True, SRC),
        Node("route", 0, 0, True, RouteNode("route", (r1, r2), show_other=True)),
    )
    edges = (
        Edge("s", "trg", "start", "src", "start", "start"),
        Edge("d", "src", "out", "route", "in", "data"),
    )
    before = Graph(base_nodes, edges)
    hidden_other = Graph(
        (base_nodes[0], base_nodes[1], Node("route", 0, 0, True, RouteNode("route", (r1, r2), show_other=False))),
        edges,
    )
    reordered = Graph(
        (base_nodes[0], base_nodes[1], Node("route", 0, 0, True, RouteNode("route", (r2, r1), show_other=True))),
        edges,
    )
    wf = Workflow("w1", "阶梯策略", "rev-1", True, False, False)
    assert revision_impact(wf, before, hidden_other, analyze(hidden_other)) == ()
    impact = revision_impact(wf, before, reordered, analyze(reordered))
    assert [(i.entry_id, i.change) for i in impact] == [("trg", "updated")]
