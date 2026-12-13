from dataclasses import replace

import pytest

import contracts.workflows as wf_contracts
from api.workflows import node_types
from contracts.common import Rejected
from contracts.data import InputSpec
from contracts.formulas import FormulaUse
from contracts.workflows import (
    BuyNode,
    CompareCondition,
    Comparison,
    ConditionGroup,
    ConstantOperand,
    Edge,
    FormulaCondition,
    FormulaOperand,
    Graph,
    ManualSchedule,
    Node,
    PortDescriptor,
    PositionsNode,
    Pricing,
    RouteNode,
    RouteRule,
    ScalarOperand,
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
                            ConditionGroup(
                                "all",
                                (CompareCondition(ScalarOperand("score"), Comparison("gt", ConstantOperand(0))),),
                            ),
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
        {"甲": Comparison("gt", ConstantOperand(0))},
        {
            "甲": Comparison("gt", ConstantOperand(0)),
            "乙": Comparison("le", ConstantOperand(1)),
            "未选": Comparison("eq", ConstantOperand(1)),
        },
        {
            "甲": Comparison("gt", ConstantOperand(0)),
            "乙": Comparison("between", ConstantOperand(2), ConstantOperand(1)),
        },
        {"甲": Comparison("gt", ConstantOperand(0)), "乙": Comparison("le", ConstantOperand(float("nan")))},
        {"甲": Comparison("gt", ConstantOperand(0)), "乙": Comparison("gt", ConstantOperand(1), ConstantOperand(2))},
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
    for bad in (
        replace(condition, comparisons={"允许": Comparison("eq", ConstantOperand(1))}),
        replace(condition, combine="any"),
    ):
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
            FormulaCondition(use_a, {"out": Comparison("gt", ConstantOperand(0))}, "all"),
            ConditionGroup(
                "any",
                (
                    FormulaCondition(use_b, {"out": Comparison("ge", ConstantOperand(1))}, "all"),
                    ConditionGroup(
                        "all", (FormulaCondition(use_c, {"out": Comparison("le", ConstantOperand(5))}, "all"),)
                    ),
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
        (ConditionGroup("any", (CompareCondition(ScalarOperand("rank"), Comparison("le", ConstantOperand(5))),)),),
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
        (
            ConditionGroup(
                "any",
                (
                    FormulaCondition(
                        use_a, {"out": Comparison("between", ConstantOperand(10), ConstantOperand(5))}, "all"
                    ),
                ),
            ),
        ),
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
        "rule-1",
        "满足",
        ConditionGroup("all", (FormulaCondition(VALUE, {"out": Comparison("gt", ConstantOperand(0))}, "all"),)),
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
    real_cond = FormulaCondition(real_use, {"out": Comparison("gt", ConstantOperand(0))}, "all")
    const_cond = FormulaCondition(const_use, {"out": Comparison("gt", ConstantOperand(0))}, "all")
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
        (
            RouteRule(
                "rule-1",
                "前3",
                ConditionGroup("all", (CompareCondition(ScalarOperand("rank"), Comparison("le", ConstantOperand(3))),)),
            ),
        ),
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
    real_cond = FormulaCondition(VALUE, {"out": Comparison("gt", ConstantOperand(0))}, "all")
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
        (
            RouteRule(
                "rule-1",
                "前3",
                ConditionGroup("all", (CompareCondition(ScalarOperand("rank"), Comparison("le", ConstantOperand(3))),)),
            ),
        ),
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


def test_unified_numeric_operands_extract_all_uses_validate_and_enforce_trade_gate():
    """
    统一数值操作数：两侧及区间上限均可选择公式/常量/名次/得分，uses 收集全部公式引用，
    无效操作数被静态拒绝，纯常量比较不可解除不可计算交易限制，而含真实因子的比较可解除限制。
    """
    ma5 = FormulaUse("ma", ("MA",), {"N": 5}, VALUE.inputs)
    ma20 = FormulaUse("ma", ("MA",), {"N": 20}, VALUE.inputs)
    ma60 = FormulaUse("ma", ("MA",), {"N": 60}, VALUE.inputs)
    close_use = FormulaUse("close", ("收盘",), {}, VALUE.inputs)

    cross_cond = CompareCondition(FormulaOperand(ma5, "MA"), Comparison("gt", FormulaOperand(ma20, "MA")))
    band_cond = CompareCondition(
        FormulaOperand(close_use, "收盘"),
        Comparison("between", FormulaOperand(ma20, "MA"), FormulaOperand(ma60, "MA")),
    )
    formula_vs_factor = FormulaCondition(
        close_use,
        {"收盘": Comparison("ge", FormulaOperand(ma20, "MA"))},
        "all",
    )
    route_cfg = RouteNode(
        "route",
        (
            RouteRule("r1", "均线金叉", ConditionGroup("all", (cross_cond, band_cond))),
            RouteRule("r2", "站上均线", ConditionGroup("all", (formula_vs_factor,))),
        ),
    )
    assert uses(route_cfg) == (ma5, ma20, close_use, ma20, ma60, close_use, ma20)
    assert (
        len(
            analyze(
                Graph(
                    (Node("s", 0, 0, True, SRC), Node("r", 0, 0, True, route_cfg)),
                    (Edge("e", "s", "out", "r", "in", "data"),),
                )
            )
        )
        == 2
    )

    # 右侧或上限引用不可用的排序名次/得分、常量非有限值、公式输出与引用不一致、非 between 带上限均拒绝
    bad_conditions = [
        (CompareCondition(FormulaOperand(ma5, "MA"), Comparison("gt", ScalarOperand("rank"))), "value"),
        (
            CompareCondition(
                FormulaOperand(ma5, "MA"), Comparison("between", ConstantOperand(1), ScalarOperand("score"))
            ),
            "value",
        ),
        (CompareCondition(ConstantOperand(float("nan")), Comparison("gt", ConstantOperand(0))), "comparisons"),
        (
            CompareCondition(FormulaOperand(replace(ma5, outputs=()), "MA"), Comparison("gt", ConstantOperand(0))),
            "comparisons",
        ),
        (CompareCondition(FormulaOperand(ma5, "OTHER"), Comparison("gt", ConstantOperand(0))), "comparisons"),
        (CompareCondition(FormulaOperand(ma5, "MA"), Comparison("between", ConstantOperand(1), None)), "comparisons"),
        (
            CompareCondition(FormulaOperand(ma5, "MA"), Comparison("gt", ConstantOperand(1), ConstantOperand(2))),
            "comparisons",
        ),
        (
            CompareCondition(ConstantOperand(1), Comparison("between", ConstantOperand(5), ConstantOperand(2))),
            "comparisons",
        ),
    ]
    for bad_cond, expected_field in bad_conditions:
        bad_g = Graph(
            (
                Node("s", 0, 0, True, SRC),
                Node(
                    "r", 0, 0, True, RouteNode("route", (RouteRule("r1", "非法", ConditionGroup("all", (bad_cond,))),))
                ),
            ),
            (Edge("e", "s", "out", "r", "in", "data"),),
        )
        with pytest.raises(Rejected) as caught:
            analyze(bad_g)
        assert (caught.value.problem.node_id, caught.value.problem.field) == ("r", expected_field)

    # 常量 vs 常量不可解除不可计算出口交易限制；常量 vs 真实因子 或 因子 vs 因子可解除限制
    route_open = RouteNode(
        "route",
        (RouteRule("r1", "主判断", ConditionGroup("all", (cross_cond,))),),
        show_incomputable=True,
    )
    const_vs_const = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "纯常量比较",
                ConditionGroup("all", (CompareCondition(ConstantOperand(10), Comparison("gt", ConstantOperand(5))),)),
            ),
        ),
    )
    sell = SellNode("sell", RULE)
    for port_id in ("r1", "other"):
        blocked = Graph(
            (
                Node("s", 0, 0, True, POS),
                Node("r1", 0, 0, True, route_open),
                Node("r2", 0, 0, True, const_vs_const),
                Node("t", 0, 0, True, sell),
            ),
            (
                Edge("e0", "s", "out", "r1", "in", "data"),
                Edge("e1", "r1", "incomputable", "r2", "in", "data"),
                Edge("e2", "r2", port_id, "t", "in", "data"),
            ),
        )
        with pytest.raises(Rejected) as caught:
            analyze(blocked)
        assert (caught.value.problem.node_id, caught.value.problem.edge_id) == ("t", "e2")

    const_vs_factor = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "常量比因子",
                ConditionGroup(
                    "all", (CompareCondition(ConstantOperand(10), Comparison("gt", FormulaOperand(ma20, "MA"))),)
                ),
            ),
        ),
    )
    allowed = Graph(
        (
            Node("s", 0, 0, True, POS),
            Node("r1", 0, 0, True, route_open),
            Node("r2", 0, 0, True, const_vs_factor),
            Node("t", 0, 0, True, sell),
        ),
        (
            Edge("e0", "s", "out", "r1", "in", "data"),
            Edge("e1", "r1", "incomputable", "r2", "in", "data"),
            Edge("e2", "r2", "r1", "t", "in", "data"),
        ),
    )
    steps_allowed = {st.node.node_id: st for st in analyze(allowed)}
    assert steps_allowed["r2"].output_port("r1").trade_eligibility == "eligible"
    assert steps_allowed["r2"].output_port("other").trade_eligibility == "eligible"


def test_rank_and_score_capability_propagation_and_illegal_reference_rejection() -> None:
    """
    验证排序名次与评分能力的逐端口推导：
    1. 单项/加权排序同时提供 ranked 与 scored；逐条件排序仅提供 ranked；
    2. 条件分流各出口与截取均保留上游 (ranked, scored)；
    3. 集合运算（并集/交集/差集）清零 ranked 与 scored，下游引用名次或评分均被拒绝；
    4. 集合运算后显式重新排序恢复相应能力。
    """
    term = SortTerm(VALUE, "descending", 1)
    rank_rule = RouteRule(
        "r_rank",
        "按名次",
        ConditionGroup("all", (CompareCondition(ScalarOperand("rank"), Comparison("le", ConstantOperand(2))),)),
    )
    score_rule = RouteRule(
        "r_score",
        "按评分",
        ConditionGroup("all", (CompareCondition(ScalarOperand("score"), Comparison("ge", ConstantOperand(60))),)),
    )

    # 1. 加权排序 -> 分流 -> 截取 -> 分流：全部保留 ranked=True, scored=True
    g_weighted = Graph(
        (
            Node("src", 0, 0, True, SRC),
            Node("s1", 0, 0, True, SortNode("sort", "weighted", (term,))),
            Node("r1", 0, 0, True, RouteNode("route", (rank_rule, score_rule), show_incomputable=True)),
            Node("t1", 0, 0, True, TakeNode("take", 2)),
            Node("r2", 0, 0, True, RouteNode("route", (rank_rule, score_rule))),
        ),
        (
            Edge("e0", "src", "out", "s1", "in", "data"),
            Edge("e1", "s1", "out", "r1", "in", "data"),
            Edge("e2", "r1", "r_rank", "t1", "in", "data"),
            Edge("e3", "t1", "out", "r2", "in", "data"),
        ),
    )
    steps = {st.node.node_id: st for st in analyze(g_weighted)}
    assert (steps["s1"].ranked, steps["s1"].scored) == (True, True)
    for pid in ("r_rank", "r_score", "other", "incomputable"):
        port_state = steps["r1"].output_port(pid)
        assert (port_state.ranked, port_state.scored) == (True, True)
    assert (steps["t1"].ranked, steps["t1"].scored) == (True, True)
    assert (steps["r2"].ranked, steps["r2"].scored) == (True, True)

    # 2. 逐条件排序 -> 截取 -> 分流：仅允许 rank，拒绝 score（含右侧操作数、区间上限与嵌套子组）
    g_lex_ok = Graph(
        (
            Node("src", 0, 0, True, SRC),
            Node("s_lex", 0, 0, True, SortNode("sort", "lexicographic", (term,))),
            Node("t1", 0, 0, True, TakeNode("take", 2)),
            Node("r1", 0, 0, True, RouteNode("route", (rank_rule,))),
        ),
        (
            Edge("e0", "src", "out", "s_lex", "in", "data"),
            Edge("e1", "s_lex", "out", "t1", "in", "data"),
            Edge("e2", "t1", "out", "r1", "in", "data"),
        ),
    )
    lex_steps = {st.node.node_id: st for st in analyze(g_lex_ok)}
    assert (lex_steps["s_lex"].ranked, lex_steps["s_lex"].scored) == (True, False)
    assert (lex_steps["r1"].ranked, lex_steps["r1"].scored) == (True, False)

    nested_score_group = ConditionGroup(
        "all",
        (
            ConditionGroup(
                "any",
                (
                    FormulaCondition(
                        VALUE,
                        {VALUE.outputs[0]: Comparison("between", ConstantOperand(0), ScalarOperand("score"))},
                        "all",
                    ),
                ),
            ),
        ),
    )
    for bad_rule in (score_rule, RouteRule("r_nested", "嵌套评分", nested_score_group)):
        g_lex_bad = Graph(
            (
                Node("src", 0, 0, True, SRC),
                Node("s_lex", 0, 0, True, SortNode("sort", "lexicographic", (term,))),
                Node("r_bad", 0, 0, True, RouteNode("route", (bad_rule,))),
            ),
            (
                Edge("e0", "src", "out", "s_lex", "in", "data"),
                Edge("e1", "s_lex", "out", "r_bad", "in", "data"),
            ),
        )
        with pytest.raises(Rejected) as caught:
            analyze(g_lex_bad)
        assert (caught.value.problem.node_id, caught.value.problem.field, caught.value.problem.port_id) == (
            "r_bad",
            "value",
            bad_rule.port_id,
        )

    # 3. 集合运算（并集/交集/差集）清零 ranked 与 scored，下游（即便经截取）引用名次或评分均拒绝；显式重排后恢复
    for op in ("union", "intersection", "difference"):
        t1, t2 = ("minuend", "subtrahend") if op == "difference" else ("in", "in")
        g_after_set = Graph(
            (
                Node("src", 0, 0, True, SRC),
                Node("s1", 0, 0, True, SortNode("sort", "single", (term,))),
                Node("r1", 0, 0, True, RouteNode("route", (rank_rule,))),
                Node("set1", 0, 0, True, SetNode("set", op)),
                Node("t1", 0, 0, True, TakeNode("take", 2)),
                Node("r_after", 0, 0, True, RouteNode("route", (rank_rule,))),
            ),
            (
                Edge("e0", "src", "out", "s1", "in", "data"),
                Edge("e1", "s1", "out", "r1", "in", "data"),
                Edge("e2", "r1", "r_rank", "set1", t1, "data"),
                Edge("e3", "r1", "other", "set1", t2, "data"),
                Edge("e4", "set1", "out", "t1", "in", "data"),
                Edge("e5", "t1", "out", "r_after", "in", "data"),
            ),
        )
        with pytest.raises(Rejected) as caught:
            analyze(g_after_set)
        assert (caught.value.problem.node_id, caught.value.problem.field, caught.value.problem.port_id) == (
            "r_after",
            "value",
            "r_rank",
        )

        g_resorted = Graph(
            (
                Node("src", 0, 0, True, SRC),
                Node("s1", 0, 0, True, SortNode("sort", "single", (term,))),
                Node("r1", 0, 0, True, RouteNode("route", (rank_rule,))),
                Node("set1", 0, 0, True, SetNode("set", op)),
                Node("s2", 0, 0, True, SortNode("sort", "single", (term,))),
                Node("r_after", 0, 0, True, RouteNode("route", (rank_rule, score_rule))),
            ),
            (
                Edge("e0", "src", "out", "s1", "in", "data"),
                Edge("e1", "s1", "out", "r1", "in", "data"),
                Edge("e2", "r1", "r_rank", "set1", t1, "data"),
                Edge("e3", "r1", "other", "set1", t2, "data"),
                Edge("e4", "set1", "out", "s2", "in", "data"),
                Edge("e5", "s2", "out", "r_after", "in", "data"),
            ),
        )
        resorted_steps = {st.node.node_id: st for st in analyze(g_resorted)}
        assert (resorted_steps["set1"].ranked, resorted_steps["set1"].scored) == (False, False)
        assert (resorted_steps["s2"].ranked, resorted_steps["s2"].scored) == (True, True)
        assert (resorted_steps["r_after"].ranked, resorted_steps["r_after"].scored) == (True, True)
