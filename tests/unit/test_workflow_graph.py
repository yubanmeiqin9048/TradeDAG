from dataclasses import replace
from typing import Literal

import pytest
from tradedag_sdk.data import InputSpec

import tradedag.workflow.models as wf_contracts
from tradedag.formula.models import ConstantValue, FieldRefValue, FormulaOutputValue, FormulaUse
from tradedag.http.routes.workflows import node_types
from tradedag.kernel.types import Rejected
from tradedag.workflow.graph import analyze, diagnose_graph, diagnose_route_rules, revision_impact, uses
from tradedag.workflow.models import (
    CompareCondition,
    Comparison,
    ConditionGroup,
    ConstantOperand,
    Edge,
    FormulaOperand,
    Graph,
    ManualSchedule,
    Node,
    NumericOperand,
    PortDescriptor,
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
    TriggerNode,
    Workflow,
    node_ports,
)

SRC = SourceNode("source", "niulai", "s")
POS = PositionsNode("positions", ("unit",))
RULE = TradeRule(1, Pricing("ask", rank=1))
VALUE = FormulaUse("f", ("out",), {}, InputSpec("day", "none", False, 1))
SORT = SortNode("sort", "single", (SortTerm(FormulaOutputValue(VALUE, "out"), "descending", 1),))
JOIN = SetNode("set", "union")
DIFF = SetNode("set", "difference")
KEEP = TakeNode("take", 1)
TRG = TriggerNode("trigger", "早盘", ManualSchedule("manual"))


def test_node_ports_declares_unified_port_contract_for_all_node_kinds():
    assert node_ports(TRG) == (PortDescriptor("start", "out", "start", "启动", (), min_edges=1, max_edges=None),)
    assert node_ports(SRC) == (
        PortDescriptor("start", "in", "start", "启动", (), min_edges=0, max_edges=None),
        PortDescriptor("out", "out", "data", "股票集合", ("stocks",), min_edges=0, max_edges=None),
    )
    assert node_ports(POS) == (
        PortDescriptor("start", "in", "start", "启动", (), min_edges=0, max_edges=None),
        PortDescriptor("out", "out", "data", "股票集合", ("stocks",), min_edges=0, max_edges=None),
    )
    assert [p.port_id for p in node_ports(JOIN)] == ["in", "out"]
    assert node_ports(DIFF) == (
        PortDescriptor("minuend", "in", "data", "保留名单", ("stocks",), min_edges=1, max_edges=1),
        PortDescriptor("subtrahend", "in", "data", "排除名单", ("stocks",), min_edges=1, max_edges=None),
        PortDescriptor("out", "out", "data", "输出", ("stocks",), min_edges=0, max_edges=None),
    )
    route_cfg = RouteNode("route", (RouteRule("rule-1", "满足", ConditionGroup("all", ())),), match_mode="exclusive")
    assert route_cfg.show_incomputable is False
    assert node_ports(route_cfg) == (
        PortDescriptor("in", "in", "data", "输入", ("stocks",), min_edges=1, max_edges=1),
        PortDescriptor("rule-1", "out", "data", "满足", ("stocks",), min_edges=0, max_edges=None, dynamic=True),
        PortDescriptor("other", "out", "data", "其他", ("stocks",), min_edges=0, max_edges=None, dynamic=False),
        PortDescriptor(
            "incomputable",
            "out",
            "data",
            "不可计算",
            ("stocks",),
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
    assert node_ports(
        TradeNode(
            "trade", "buy", "fixed", ("unit",), TradeSizing("fixed_shares", ConstantValue(float(100), "shares")), RULE
        )
    ) == (PortDescriptor("in", "in", "data", "股票输入", ("stocks",), min_edges=1, max_edges=1),)
    assert node_ports(TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), RULE)) == (
        PortDescriptor("in", "in", "data", "股票输入", ("stocks",), min_edges=1, max_edges=1),
    )


@pytest.mark.parametrize(
    ("configs", "connections", "node", "edge"),
    [
        ((SRC, TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), RULE)), ((0, "out", 1, "in"),), "1", "e0"),
        (
            (
                SRC,
                TradeNode(
                    "trade",
                    "buy",
                    "fixed",
                    ("unit",),
                    TradeSizing("fixed_shares", ConstantValue(float(100), "shares")),
                    RULE,
                ),
                KEEP,
            ),
            ((0, "out", 1, "in"), (1, "out", 2, "in")),
            "1",
            "e1",
        ),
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
                                (
                                    CompareCondition(
                                        FieldRefValue("sort", "score"), Comparison("gt", ConstantOperand(0))
                                    ),
                                ),
                            ),
                        ),
                    ),
                    match_mode="exclusive",
                ),
            ),
            ((0, "out", 1, "in"), (1, "out", 3, "in"), (2, "out", 3, "in"), (3, "out", 4, "in")),
            "4",
            None,
        ),
        (
            (SRC, SortNode("sort", "weighted", (SortTerm(FormulaOutputValue(VALUE, "out"), "ascending", 0),))),
            ((0, "out", 1, "in"),),
            "1",
            None,
        ),
        (
            (SRC, SortNode("sort", "weighted", (SortTerm(FormulaOutputValue(VALUE, "out"), "ascending", -1),))),
            ((0, "out", 1, "in"),),
            "1",
            None,
        ),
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
    wf = Workflow("w1", "差集策略", "r1", True, False, False, False)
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


def test_filter_only_formula_uses_signal_equality():
    use = replace(VALUE, outputs=())
    condition = CompareCondition(FormulaOutputValue(use, None), Comparison("eq", ConstantValue(1.0)))
    rule = RouteRule("rule-1", "满足", ConditionGroup("all", (condition,)))
    config = RouteNode("route", (rule,), match_mode="exclusive")
    graph = Graph(
        (Node("src", 0, 0, True, SRC), Node("route", 0, 0, True, config)),
        (Edge("e", "src", "out", "route", "in", "data"),),
    )
    steps = analyze(graph)
    route_step = next(s for s in steps if s.node.node_id == "route")
    assert [p.port.port_id for p in route_step.output_ports] == ["rule-1", "other", "incomputable"]
    for bad in (
        CompareCondition(FormulaOutputValue(use, "允许"), Comparison("eq", ConstantValue(1.0))),
        CompareCondition(FormulaOutputValue(use, None), Comparison("gt", ConstantValue(0.0))),
    ):
        node = replace(
            graph.nodes[1],
            config=RouteNode(
                "route", (replace(rule, condition=ConditionGroup("all", (bad,))),), match_mode="exclusive"
            ),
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
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
                ),
            ),
            "rules",
        ),
        (
            (
                RouteRule(
                    "other",
                    "冲突",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
                ),
            ),
            "ports",
        ),
        (
            (
                RouteRule(
                    "incomputable",
                    "保留",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
                ),
            ),
            "ports",
        ),
        (
            (
                RouteRule(
                    "",
                    "空端口",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
                ),
            ),
            "ports",
        ),
        (
            (
                RouteRule(
                    "rule-1",
                    "   ",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
                ),
            ),
            "rules",
        ),
        (
            (
                RouteRule(
                    "rule-1",
                    "其他",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
                ),
            ),
            "rules",
        ),
        (
            (
                RouteRule(
                    "rule-1",
                    "同档",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
                ),
                RouteRule(
                    "rule-2",
                    "同档",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
                ),
            ),
            "rules",
        ),
        (
            (
                RouteRule(
                    "rule-1",
                    "一档",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
                ),
                RouteRule(
                    "rule-1",
                    "二档",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
                        ),
                    ),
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
                            CompareCondition(
                                FormulaOutputValue(replace(VALUE, outputs=()), None),
                                Comparison("eq", ConstantValue(1.0)),
                            ),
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
        (Node("src", 0, 0, True, SRC), Node("route", 0, 0, True, RouteNode("route", rules, match_mode="exclusive"))),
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
            CompareCondition(FormulaOutputValue(use_a, "out"), Comparison("gt", ConstantOperand(0))),
            ConditionGroup(
                "any",
                (
                    CompareCondition(FormulaOutputValue(use_b, "out"), Comparison("ge", ConstantOperand(1))),
                    ConditionGroup(
                        "all",
                        (CompareCondition(FormulaOutputValue(use_c, "out"), Comparison("le", ConstantOperand(5))),),
                    ),
                ),
            ),
        ),
    )
    config = RouteNode("route", (RouteRule("rule-1", "嵌套", nested),), match_mode="exclusive")
    assert uses(config) == (use_a, use_b, use_c)
    graph = Graph(
        (Node("src", 0, 0, True, SRC), Node("route", 0, 0, True, config)),
        (Edge("e", "src", "out", "route", "in", "data"),),
    )
    assert len(analyze(graph)) == 2

    bad_scalar = ConditionGroup(
        "all",
        (
            ConditionGroup(
                "any", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantOperand(5))),)
            ),
        ),
    )
    with pytest.raises(Rejected) as caught_scalar:
        analyze(
            Graph(
                (
                    Node("src", 0, 0, True, SRC),
                    Node(
                        "route",
                        0,
                        0,
                        True,
                        RouteNode("route", (RouteRule("rule-1", "名次", bad_scalar),), match_mode="exclusive"),
                    ),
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
                    CompareCondition(
                        FormulaOutputValue(use_a, "out"), Comparison("between", ConstantOperand(10), ConstantOperand(5))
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
                    Node(
                        "route",
                        0,
                        0,
                        True,
                        RouteNode("route", (RouteRule("rule-1", "区间", bad_range),), match_mode="exclusive"),
                    ),
                ),
                (Edge("e", "src", "out", "route", "in", "data"),),
            )
        )
    assert (caught_range.value.problem.node_id, caught_range.value.problem.field) == ("route", "comparisons")


@pytest.mark.parametrize(("outputs", "output"), [((), "甲"), (("甲", "乙"), "甲"), (("甲",), None)])
def test_sort_term_requires_single_matching_output(outputs, output):
    config = SortNode(
        "sort",
        "single",
        (SortTerm(FormulaOutputValue(replace(VALUE, outputs=outputs), output), "descending", 1),),
    )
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
        ConditionGroup(
            "all", (CompareCondition(FormulaOutputValue(VALUE, "out"), Comparison("gt", ConstantOperand(0))),)
        ),
    )
    graph = Graph(
        (
            Node("pos", 0, 0, True, POS),
            Node(
                "route", 0, 0, True, RouteNode("route", (real_rule,), match_mode="exclusive", show_incomputable=False)
            ),
            Node("alt", 0, 0, True, RouteNode("route", (real_rule,), match_mode="exclusive")),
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
    from tradedag.workflow.graph import dump

    real_use = VALUE
    const_use = FormulaUse("const-f", ("out",), {}, VALUE.inputs)
    real_cond = CompareCondition(FormulaOutputValue(real_use, "out"), Comparison("gt", ConstantOperand(0)))
    const_cond = CompareCondition(FormulaOutputValue(const_use, "out"), Comparison("gt", ConstantOperand(0)))
    route_open = RouteNode(
        "route",
        (RouteRule("rule-1", "满足", ConditionGroup("all", (real_cond,))),),
        match_mode="exclusive",
        show_incomputable=True,
    )
    const_route = RouteNode(
        "route",
        (RouteRule("rule-1", "纯常量", ConditionGroup("all", (const_cond,))),),
        match_mode="exclusive",
        show_other=True,
    )
    sell = TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), RULE)
    buy = TradeNode(
        "trade", "buy", "fixed", ("unit",), TradeSizing("fixed_shares", ConstantValue(float(100), "shares")), RULE
    )
    const_sort = SortNode("sort", "single", (SortTerm(FormulaOutputValue(const_use, "out"), "descending", 1),))

    for start_node, trade_node in ((POS, sell), (SRC, buy)):
        g = Graph(
            (Node("s", 0, 0, True, start_node), Node("r", 0, 0, True, route_open), Node("t", 0, 0, True, trade_node)),
            (Edge("e0", "s", "out", "r", "in", "data"), Edge("e1", "r", "incomputable", "t", "in", "data")),
        )
        with pytest.raises(Rejected) as caught:
            analyze(g)
        assert (caught.value.problem.node_id, caught.value.problem.edge_id) == ("t", "e1")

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

    rank_route = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "前3",
                ConditionGroup(
                    "all", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantOperand(3))),)
                ),
            ),
        ),
        match_mode="exclusive",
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

    mixed_use = FormulaUse("mixed", ("A", "B"), {}, InputSpec("day", "none", False, 1))
    const_use_b = {dump(replace(mixed_use, outputs=("B",)))}

    def _mixed_graph(combine: Literal["all", "any"], port_id: str, b_threshold: NumericOperand) -> Graph:
        cond = ConditionGroup(
            combine,
            (
                CompareCondition(
                    FormulaOutputValue(replace(mixed_use, outputs=("A",)), "A"), Comparison("gt", ConstantOperand(0))
                ),
                CompareCondition(
                    FormulaOutputValue(replace(mixed_use, outputs=("B",)), "B"), Comparison("eq", b_threshold)
                ),
            ),
        )
        r2 = RouteNode(
            "route",
            (RouteRule("rule-1", "多输出", ConditionGroup("all", (cond,))),),
            match_mode="exclusive",
            show_other=True,
        )
        return Graph(
            (
                Node("s", 0, 0, True, POS),
                Node("r1", 0, 0, True, route_open),
                Node("r2", 0, 0, True, r2),
                Node("t", 0, 0, True, sell),
            ),
            (
                Edge("e0", "s", "out", "r1", "in", "data"),
                Edge("e1", "r1", "incomputable", "r2", "in", "data"),
                Edge("e2", "r2", port_id, "t", "in", "data"),
            ),
        )

    with pytest.raises(Rejected) as caught:
        analyze(_mixed_graph("any", "rule-1", ConstantOperand(1)), constant_uses=const_use_b)
    assert (caught.value.problem.node_id, caught.value.problem.edge_id) == ("t", "e2")
    analyze(_mixed_graph("any", "other", ConstantOperand(1)), constant_uses=const_use_b)

    with pytest.raises(Rejected) as caught:
        analyze(_mixed_graph("all", "other", ConstantOperand(2)), constant_uses=const_use_b)
    assert (caught.value.problem.node_id, caught.value.problem.edge_id) == ("t", "e2")
    analyze(_mixed_graph("all", "rule-1", ConstantOperand(2)), constant_uses=const_use_b)

    real_rhs = FormulaOperand(VALUE, "out")
    analyze(_mixed_graph("any", "rule-1", real_rhs), constant_uses=const_use_b)
    analyze(_mixed_graph("all", "other", real_rhs), constant_uses=const_use_b)


def test_incomputable_trade_gate_allows_valid_alternative_judgments_and_mixed_union():
    real_cond = CompareCondition(FormulaOutputValue(VALUE, "out"), Comparison("gt", ConstantOperand(0)))
    route_open = RouteNode(
        "route",
        (RouteRule("rule-1", "满足", ConditionGroup("all", (real_cond,))),),
        match_mode="exclusive",
        show_incomputable=True,
    )
    alt_route = RouteNode(
        "route",
        (RouteRule("rule-1", "替代", ConditionGroup("all", (real_cond,))),),
        match_mode="exclusive",
        show_other=True,
    )
    sell = TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), RULE)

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

    rank_route = RouteNode(
        "route",
        (
            RouteRule(
                "rule-1",
                "前3",
                ConditionGroup(
                    "all", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantOperand(3))),)
                ),
            ),
        ),
        match_mode="exclusive",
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
    rule = RouteRule(
        "tier-1",
        "高收益",
        ConditionGroup(
            "all",
            (
                CompareCondition(
                    FormulaOutputValue(replace(VALUE, outputs=()), None), Comparison("eq", ConstantValue(1.0))
                ),
            ),
        ),
    )
    hidden_unconnected = Graph(
        (
            Node("src", 0, 0, True, SRC),
            Node("route", 0, 0, True, RouteNode("route", (rule,), match_mode="exclusive", show_other=False)),
        ),
        (Edge("e1", "src", "out", "route", "in", "data"),),
    )
    steps = analyze(hidden_unconnected)
    route_step = next(s for s in steps if s.node.node_id == "route")
    assert [p.port.port_id for p in route_step.output_ports] == ["tier-1", "other", "incomputable"]

    hidden_connected = Graph(
        (
            Node("src", 0, 0, True, SRC),
            Node("route", 0, 0, True, RouteNode("route", (rule,), match_mode="exclusive", show_other=False)),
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
    r1 = RouteRule(
        "tier-20",
        "收益率 >= 20%",
        ConditionGroup(
            "all",
            (
                CompareCondition(
                    FormulaOutputValue(replace(VALUE, outputs=()), None), Comparison("eq", ConstantValue(1.0))
                ),
            ),
        ),
    )
    r2 = RouteRule(
        "tier-10",
        "收益率 >= 10%",
        ConditionGroup(
            "all",
            (
                CompareCondition(
                    FormulaOutputValue(replace(VALUE, outputs=()), None), Comparison("eq", ConstantValue(1.0))
                ),
            ),
        ),
    )
    base_nodes = (
        Node("trg", 0, 0, True, TRG),
        Node("src", 0, 0, True, SRC),
        Node("route", 0, 0, True, RouteNode("route", (r1, r2), match_mode="exclusive", show_other=True)),
    )
    edges = (
        Edge("s", "trg", "start", "src", "start", "start"),
        Edge("d", "src", "out", "route", "in", "data"),
    )
    before = Graph(base_nodes, edges)
    hidden_other = Graph(
        (
            base_nodes[0],
            base_nodes[1],
            Node("route", 0, 0, True, RouteNode("route", (r1, r2), match_mode="exclusive", show_other=False)),
        ),
        edges,
    )
    reordered = Graph(
        (
            base_nodes[0],
            base_nodes[1],
            Node("route", 0, 0, True, RouteNode("route", (r2, r1), match_mode="exclusive", show_other=True)),
        ),
        edges,
    )
    wf = Workflow("w1", "阶梯策略", "rev-1", True, False, False, False)
    assert revision_impact(wf, before, hidden_other, analyze(hidden_other)) == ()
    impact = revision_impact(wf, before, reordered, analyze(reordered))
    assert [(i.entry_id, i.change) for i in impact] == [("trg", "updated")]
    independent_config = RouteNode("route", (r1, r2), match_mode="independent")
    independent = Graph((*base_nodes[:2], replace(base_nodes[2], config=independent_config)), edges)
    independent_reordered = Graph(
        (*base_nodes[:2], replace(base_nodes[2], config=replace(independent_config, rules=(r2, r1)))), edges
    )
    assert revision_impact(wf, independent, independent_reordered, analyze(independent_reordered)) == ()


def test_unified_numeric_operands_extract_all_uses_validate_and_enforce_trade_gate():
    ma5 = FormulaUse("ma", ("MA",), {"N": ConstantValue(5)}, VALUE.inputs)
    ma20 = FormulaUse("ma", ("MA",), {"N": ConstantValue(20)}, VALUE.inputs)
    ma60 = FormulaUse("ma", ("MA",), {"N": ConstantValue(60)}, VALUE.inputs)
    close_use = FormulaUse("close", ("收盘",), {}, VALUE.inputs)

    cross_cond = CompareCondition(FormulaOperand(ma5, "MA"), Comparison("gt", FormulaOperand(ma20, "MA")))
    band_cond = CompareCondition(
        FormulaOperand(close_use, "收盘"),
        Comparison("between", FormulaOperand(ma20, "MA"), FormulaOperand(ma60, "MA")),
    )
    formula_vs_factor = CompareCondition(
        FormulaOutputValue(close_use, "收盘"), Comparison("ge", FormulaOperand(ma20, "MA"))
    )
    route_cfg = RouteNode(
        "route",
        (
            RouteRule("r1", "均线金叉", ConditionGroup("all", (cross_cond, band_cond))),
            RouteRule("r2", "站上均线", ConditionGroup("all", (formula_vs_factor,))),
        ),
        match_mode="exclusive",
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

    bad_conditions = [
        (CompareCondition(FormulaOperand(ma5, "MA"), Comparison("gt", FieldRefValue("sort", "rank"))), "value"),
        (
            CompareCondition(
                FormulaOperand(ma5, "MA"), Comparison("between", ConstantOperand(1), FieldRefValue("sort", "score"))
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
                    "r",
                    0,
                    0,
                    True,
                    RouteNode(
                        "route", (RouteRule("r1", "非法", ConditionGroup("all", (bad_cond,))),), match_mode="exclusive"
                    ),
                ),
            ),
            (Edge("e", "s", "out", "r", "in", "data"),),
        )
        with pytest.raises(Rejected) as caught:
            analyze(bad_g)
        assert (caught.value.problem.node_id, caught.value.problem.field) == ("r", expected_field)

    route_open = RouteNode(
        "route",
        (RouteRule("r1", "主判断", ConditionGroup("all", (cross_cond,))),),
        match_mode="exclusive",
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
        match_mode="exclusive",
        show_other=True,
    )
    sell = TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), RULE)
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
        match_mode="exclusive",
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
    term = SortTerm(FormulaOutputValue(VALUE, "out"), "descending", 1)
    rank_rule = RouteRule(
        "r_rank",
        "按名次",
        ConditionGroup("all", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantOperand(2))),)),
    )
    score_rule = RouteRule(
        "r_score",
        "按评分",
        ConditionGroup(
            "all", (CompareCondition(FieldRefValue("sort", "score"), Comparison("ge", ConstantOperand(60))),)
        ),
    )

    g_weighted = Graph(
        (
            Node("src", 0, 0, True, SRC),
            Node("s1", 0, 0, True, SortNode("sort", "weighted", (term,))),
            Node(
                "r1",
                0,
                0,
                True,
                RouteNode("route", (rank_rule, score_rule), match_mode="exclusive", show_incomputable=True),
            ),
            Node("t1", 0, 0, True, TakeNode("take", 2)),
            Node("r2", 0, 0, True, RouteNode("route", (rank_rule, score_rule), match_mode="exclusive")),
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

    g_lex_ok = Graph(
        (
            Node("src", 0, 0, True, SRC),
            Node("s_lex", 0, 0, True, SortNode("sort", "lexicographic", (term,))),
            Node("t1", 0, 0, True, TakeNode("take", 2)),
            Node("r1", 0, 0, True, RouteNode("route", (rank_rule,), match_mode="exclusive")),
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
                    CompareCondition(
                        FormulaOutputValue(VALUE, VALUE.outputs[0]),
                        Comparison("between", ConstantOperand(0), FieldRefValue("sort", "score")),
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
                Node("r_bad", 0, 0, True, RouteNode("route", (bad_rule,), match_mode="exclusive")),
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

    for op in ("union", "intersection", "difference"):
        t1, t2 = ("minuend", "subtrahend") if op == "difference" else ("in", "in")
        g_after_set = Graph(
            (
                Node("src", 0, 0, True, SRC),
                Node("s1", 0, 0, True, SortNode("sort", "single", (term,))),
                Node("r1", 0, 0, True, RouteNode("route", (rank_rule,), match_mode="exclusive", show_other=True)),
                Node("set1", 0, 0, True, SetNode("set", op)),
                Node("t1", 0, 0, True, TakeNode("take", 2)),
                Node("r_after", 0, 0, True, RouteNode("route", (rank_rule,), match_mode="exclusive")),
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
                Node("r1", 0, 0, True, RouteNode("route", (rank_rule,), match_mode="exclusive", show_other=True)),
                Node("set1", 0, 0, True, SetNode("set", op)),
                Node("s2", 0, 0, True, SortNode("sort", "single", (term,))),
                Node("r_after", 0, 0, True, RouteNode("route", (rank_rule, score_rule), match_mode="exclusive")),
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


def test_route_diagnostics_detects_shadowing_duplicate_and_contradiction_without_blocking():
    ret_use = FormulaUse(
        "builtin-position-return", ("return_pct",), {"scale": ConstantValue(1.0)}, InputSpec("day", "none", False, 1)
    )
    held_use = FormulaUse("builtin-position-held-days", ("held_days",), {}, InputSpec("day", "none", False, 1))

    def ge_rule(port_id: str, name: str, threshold: float) -> RouteRule:
        return RouteRule(
            port_id,
            name,
            ConditionGroup(
                "all",
                (
                    CompareCondition(
                        FormulaOutputValue(ret_use, "return_pct"), Comparison("ge", ConstantOperand(threshold))
                    ),
                ),
            ),
        )

    shadowed_cfg = RouteNode(
        "route", (ge_rule("r10", "至少10%", 10.0), ge_rule("r20", "至少20%", 20.0)), match_mode="exclusive"
    )
    g_shadowed = Graph(
        (Node("p", 0, 0, True, POS), Node("rt", 0, 0, True, shadowed_cfg)),
        (Edge("e1", "p", "out", "rt", "in", "data"),),
    )
    assert len(analyze(g_shadowed)) == 2
    warnings = diagnose_graph(g_shadowed)
    assert len(warnings) == 1
    w = warnings[0]
    assert (w.kind, w.node_id, w.port_id, w.related_port_id) == ("shadowed", "rt", "r20", "r10")
    assert "至少20%" in w.message and "至少10%" in w.message
    assert diagnose_route_rules("rt", replace(shadowed_cfg, match_mode="independent")) == ()

    reordered_cfg = RouteNode(
        "route", (ge_rule("r20", "至少20%", 20.0), ge_rule("r10", "至少10%", 10.0)), match_mode="exclusive"
    )
    assert diagnose_route_rules("rt", reordered_cfg) == ()

    dup_cfg = RouteNode(
        "route",
        (
            ge_rule("r1", "首路", 10.0),
            RouteRule(
                "r2",
                "次路",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(
                            FormulaOperand(ret_use, "return_pct"),
                            Comparison("ge", ConstantOperand(10.0)),
                        ),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    dup_warnings = diagnose_route_rules("rt", dup_cfg)
    assert len(dup_warnings) == 1
    (duplicate,) = diagnose_route_rules("rt", replace(dup_cfg, match_mode="independent"))
    assert duplicate.kind == "duplicate" and "不会命中" not in duplicate.message
    assert (dup_warnings[0].kind, dup_warnings[0].port_id, dup_warnings[0].related_port_id) == ("duplicate", "r2", "r1")

    contradiction_cases = [
        (Comparison("ge", ConstantOperand(20.0)), Comparison("le", ConstantOperand(10.0))),
        (Comparison("gt", ConstantOperand(5.0)), Comparison("lt", ConstantOperand(5.0))),
        (Comparison("gt", ConstantOperand(5.0)), Comparison("le", ConstantOperand(5.0))),
        (Comparison("eq", ConstantOperand(5.0)), Comparison("eq", ConstantOperand(10.0))),
        (Comparison("eq", ConstantOperand(5.0)), Comparison("ne", ConstantOperand(5.0))),
        (Comparison("between", ConstantOperand(10.0), ConstantOperand(20.0)), Comparison("gt", ConstantOperand(20.0))),
        (Comparison("between", ConstantOperand(10.0), ConstantOperand(20.0)), Comparison("lt", ConstantOperand(10.0))),
    ]
    for idx, (c1, c2) in enumerate(contradiction_cases):
        cfg = RouteNode(
            "route",
            (
                RouteRule(
                    f"c{idx}",
                    f"矛盾{idx}",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(FormulaOperand(ret_use, "return_pct"), c1),
                            CompareCondition(FormulaOperand(ret_use, "return_pct"), c2),
                        ),
                    ),
                ),
            ),
            match_mode="exclusive",
        )
        ws = diagnose_route_rules("rt", cfg)
        assert len(ws) == 1 and ws[0].kind == "contradiction" and ws[0].port_id == f"c{idx}"

    for c1, c2 in (
        (Comparison("ge", ConstantOperand(5.0)), Comparison("le", ConstantOperand(5.0))),
        (Comparison("between", ConstantOperand(10.0), ConstantOperand(20.0)), Comparison("ge", ConstantOperand(20.0))),
    ):
        cfg = RouteNode(
            "route",
            (
                RouteRule(
                    "ok",
                    "边界可满足",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(FormulaOperand(ret_use, "return_pct"), c1),
                            CompareCondition(FormulaOperand(ret_use, "return_pct"), c2),
                        ),
                    ),
                ),
            ),
            match_mode="exclusive",
        )
        assert diagnose_route_rules("rt", cfg) == ()

    compound_shadow = RouteNode(
        "route",
        (
            ge_rule("r1", "宽松", 10.0),
            RouteRule(
                "r2",
                "更严且加持有天数",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(
                            FormulaOperand(ret_use, "return_pct"), Comparison("ge", ConstantOperand(20.0))
                        ),
                        CompareCondition(FormulaOperand(held_use, "held_days"), Comparison("ge", ConstantOperand(5.0))),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    cw = diagnose_route_rules("rt", compound_shadow)
    assert len(cw) == 1 and (cw[0].kind, cw[0].port_id, cw[0].related_port_id) == ("shadowed", "r2", "r1")

    rank_shadow = RouteNode(
        "route",
        (
            RouteRule(
                "rk10",
                "前10",
                ConditionGroup(
                    "all", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantOperand(10.0))),)
                ),
            ),
            RouteRule(
                "rk5",
                "前5",
                ConditionGroup(
                    "all", (CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantOperand(5.0))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    rw = diagnose_route_rules("rt", rank_shadow)
    assert len(rw) == 1 and (rw[0].kind, rw[0].port_id, rw[0].related_port_id) == ("shadowed", "rk5", "rk10")


def test_route_diagnostics_does_not_false_positive_on_different_params_inputs_outputs_or_complex_formulas():
    ma5 = FormulaUse("ma", ("MA",), {"period": ConstantValue(5.0)}, InputSpec("day", "none", False, 30))
    ma20 = FormulaUse("ma", ("MA",), {"period": ConstantValue(20.0)}, InputSpec("day", "none", False, 30))
    ma20_week = FormulaUse("ma", ("MA",), {"period": ConstantValue(20.0)}, InputSpec("60m", "none", False, 30))
    macd_dif = FormulaUse("macd", ("dif",), {"fast": ConstantValue(12.0)}, InputSpec("day", "none", False, 60))
    macd_dea = FormulaUse("macd", ("dea",), {"fast": ConstantValue(12.0)}, InputSpec("day", "none", False, 60))
    held = FormulaUse("held", ("held_days",), {}, InputSpec("day", "none", False, 1))

    diff_param_shadow = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "MA5",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(ma5, "MA"), Comparison("ge", ConstantOperand(10.0))),)
                ),
            ),
            RouteRule(
                "r2",
                "MA20",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(ma20, "MA"), Comparison("ge", ConstantOperand(20.0))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    assert diagnose_route_rules("rt", diff_param_shadow) == ()

    diff_param_contra = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "双均线",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(FormulaOperand(ma5, "MA"), Comparison("ge", ConstantOperand(20.0))),
                        CompareCondition(FormulaOperand(ma20, "MA"), Comparison("le", ConstantOperand(10.0))),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    assert diagnose_route_rules("rt", diff_param_contra) == ()

    diff_input = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "日线",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(ma20, "MA"), Comparison("ge", ConstantOperand(10.0))),)
                ),
            ),
            RouteRule(
                "r2",
                "周线",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(ma20_week, "MA"), Comparison("ge", ConstantOperand(20.0))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    assert diagnose_route_rules("rt", diff_input) == ()

    diff_output = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "DIF",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(macd_dif, "dif"), Comparison("ge", ConstantOperand(0.0))),)
                ),
            ),
            RouteRule(
                "r2",
                "DEA",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(macd_dea, "dea"), Comparison("ge", ConstantOperand(1.0))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    assert diagnose_route_rules("rt", diff_output) == ()

    factor_vs_factor = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "交叉1",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(ma5, "MA"), Comparison("gt", FormulaOperand(ma20, "MA"))),)
                ),
            ),
            RouteRule(
                "r2",
                "交叉2",
                ConditionGroup(
                    "all",
                    (CompareCondition(FormulaOperand(ma5, "MA"), Comparison("gt", FormulaOperand(ma20_week, "MA"))),),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    assert diagnose_route_rules("rt", factor_vs_factor) == ()

    strict_before_inclusive = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "大于10",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(ma5, "MA"), Comparison("gt", ConstantOperand(10.0))),)
                ),
            ),
            RouteRule(
                "r2",
                "至少10",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(ma5, "MA"), Comparison("ge", ConstantOperand(10.0))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    assert diagnose_route_rules("rt", strict_before_inclusive) == ()

    extra_conjunct_earlier = RouteNode(
        "route",
        (
            RouteRule(
                "r1",
                "组合",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(FormulaOperand(ma5, "MA"), Comparison("ge", ConstantOperand(10.0))),
                        CompareCondition(FormulaOperand(held, "held_days"), Comparison("ge", ConstantOperand(5.0))),
                    ),
                ),
            ),
            RouteRule(
                "r2",
                "仅均线",
                ConditionGroup(
                    "all", (CompareCondition(FormulaOperand(ma5, "MA"), Comparison("ge", ConstantOperand(20.0))),)
                ),
            ),
        ),
        match_mode="exclusive",
    )
    assert diagnose_route_rules("rt", extra_conjunct_earlier) == ()


def test_signal_output_validation_only_allows_boolean_eq_and_forbids_numeric_rhs():
    sig_use = FormulaUse("limit-status", ("收盘涨停",), {}, InputSpec("day", "none", False, 5))
    num_use = FormulaUse("price", ("现价",), {}, InputSpec("day", "none", False, 5))
    signals = {"limit-status": frozenset({"收盘涨停"})}

    def graph_with_condition(cond: CompareCondition) -> Graph:
        return Graph(
            (
                Node("t", 0, 0, True, TRG),
                Node("s", 100, 0, True, SRC),
                Node(
                    "r",
                    200,
                    0,
                    True,
                    RouteNode(
                        "route",
                        (RouteRule("r1", "命中", ConditionGroup("all", (cond,))),),
                        match_mode="exclusive",
                    ),
                ),
            ),
            (
                Edge("e1", "t", "start", "s", "start", "start"),
                Edge("e2", "s", "out", "r", "in", "data"),
            ),
        )

    for expected in (0.0, 1.0):
        analyze(
            graph_with_condition(
                CompareCondition(FormulaOutputValue(sig_use, "收盘涨停"), Comparison("eq", ConstantOperand(expected)))
            ),
            signal_outputs=signals,
        )
        analyze(
            graph_with_condition(
                CompareCondition(FormulaOperand(sig_use, "收盘涨停"), Comparison("eq", ConstantOperand(expected)))
            ),
            signal_outputs=signals,
        )

    invalid_signal_comparisons = (
        Comparison("gt", ConstantOperand(0.0)),
        Comparison("ge", ConstantOperand(1.0)),
        Comparison("ne", ConstantOperand(0.0)),
        Comparison("eq", ConstantOperand(2.0)),
        Comparison("between", ConstantOperand(0.0), ConstantOperand(1.0)),
        Comparison("eq", FormulaOperand(num_use, "现价")),
    )
    for bad in invalid_signal_comparisons:
        with pytest.raises(Rejected) as exc_f:
            analyze(
                graph_with_condition(CompareCondition(FormulaOutputValue(sig_use, "收盘涨停"), bad)),
                signal_outputs=signals,
            )
        assert exc_f.value.problem.field == "comparisons"
        with pytest.raises(Rejected) as exc_c:
            analyze(
                graph_with_condition(CompareCondition(FormulaOperand(sig_use, "收盘涨停"), bad)),
                signal_outputs=signals,
            )
        assert exc_c.value.problem.field == "comparisons"

    for bad_rhs in (
        Comparison("gt", FormulaOperand(sig_use, "收盘涨停")),
        Comparison("between", ConstantOperand(0.0), FormulaOperand(sig_use, "收盘涨停")),
    ):
        with pytest.raises(Rejected) as exc_rhs:
            analyze(
                graph_with_condition(CompareCondition(FormulaOperand(num_use, "现价"), bad_rhs)),
                signal_outputs=signals,
            )
        assert exc_rhs.value.problem.field == "comparisons"


def test_signal_route_diagnostics_projects_to_discrete_boolean_domain():
    sig_use = FormulaUse("limit-status", ("收盘涨停",), {}, InputSpec("day", "none", False, 5))
    signals = {"limit-status": frozenset({"收盘涨停"})}
    sig_yes = CompareCondition(FormulaOutputValue(sig_use, "收盘涨停"), Comparison("eq", ConstantOperand(1.0)))
    sig_no = CompareCondition(FormulaOutputValue(sig_use, "收盘涨停"), Comparison("eq", ConstantOperand(0.0)))

    contradictory = RouteNode(
        "route",
        (RouteRule("r1", "矛盾", ConditionGroup("all", (sig_yes, sig_no))),),
        match_mode="exclusive",
    )
    warnings = diagnose_route_rules("rt", contradictory, signal_outputs=signals)
    assert len(warnings) == 1 and warnings[0].kind == "contradiction"

    exhaustive_shadow = RouteNode(
        "route",
        (
            RouteRule("r1", "全部", ConditionGroup("any", (sig_yes, sig_no))),
            RouteRule("r2", "涨停", ConditionGroup("all", (sig_yes,))),
        ),
        match_mode="exclusive",
    )
    sw = diagnose_route_rules("rt", exhaustive_shadow, signal_outputs=signals)
    assert len(sw) == 1 and (sw[0].kind, sw[0].port_id, sw[0].related_port_id) == ("shadowed", "r2", "r1")

    equiv_dup = RouteNode(
        "route",
        (
            RouteRule("r1", "是", ConditionGroup("all", (sig_yes,))),
            RouteRule(
                "r2",
                "大于0",
                ConditionGroup(
                    "all",
                    (
                        CompareCondition(
                            FormulaOutputValue(sig_use, "收盘涨停"), Comparison("gt", ConstantOperand(0.0))
                        ),
                    ),
                ),
            ),
        ),
        match_mode="exclusive",
    )
    dw = diagnose_route_rules("rt", equiv_dup, signal_outputs=signals)
    assert len(dw) == 1 and (dw[0].kind, dw[0].port_id, dw[0].related_port_id) == ("duplicate", "r2", "r1")


def test_unified_stock_collection_ports_remove_strategy_hits_and_add_securities():
    from tradedag.kernel.types import Security

    assert not hasattr(wf_contracts, "StrategyHitsNode")
    assert hasattr(wf_contracts, "SecuritiesNode")
    sec_cfg = wf_contracts.SecuritiesNode("securities", (Security("SZ", "000001"),))
    assert node_ports(SRC) == (
        PortDescriptor("start", "in", "start", "启动", (), min_edges=0, max_edges=None),
        PortDescriptor("out", "out", "data", "股票集合", ("stocks",), min_edges=0, max_edges=None),
    )
    assert node_ports(POS) == (
        PortDescriptor("start", "in", "start", "启动", (), min_edges=0, max_edges=None),
        PortDescriptor("out", "out", "data", "股票集合", ("stocks",), min_edges=0, max_edges=None),
    )
    assert node_ports(sec_cfg) == (
        PortDescriptor("start", "in", "start", "启动", (), min_edges=0, max_edges=None),
        PortDescriptor("out", "out", "data", "股票集合", ("stocks",), min_edges=0, max_edges=None),
    )
    assert node_ports(DIFF) == (
        PortDescriptor("minuend", "in", "data", "保留名单", ("stocks",), min_edges=1, max_edges=1),
        PortDescriptor("subtrahend", "in", "data", "排除名单", ("stocks",), min_edges=1, max_edges=None),
        PortDescriptor("out", "out", "data", "输出", ("stocks",), min_edges=0, max_edges=None),
    )
    palette = node_types()
    kinds = {item.kind for item in palette}
    assert "strategy_hits" not in kinds
    assert "securities" in kinds


def test_mixed_source_positions_and_securities_set_operations_and_field_validation():
    from tradedag.kernel.types import Security

    sec_node = Node("manual", 0, 0, True, wf_contracts.SecuritiesNode("securities", (Security("SH", "600519"),)))
    src1 = Node("s1", 0, 80, True, SourceNode("source", "niulai", "a"))
    src2 = Node("s2", 0, 160, True, SourceNode("source", "niulai", "b"))
    pos = Node("pos", 0, 240, True, PositionsNode("positions", ("u1", "u2")))
    union = Node("u", 160, 80, True, SetNode("set", "union"))
    diff = Node("d", 320, 80, True, SetNode("set", "difference"))
    hits_route = Node(
        "r",
        480,
        80,
        True,
        RouteNode(
            "route",
            (
                RouteRule(
                    "two_plus",
                    "至少两家",
                    ConditionGroup(
                        "all",
                        (
                            CompareCondition(
                                FieldRefValue("source", "strategy_hit_count"), Comparison("ge", ConstantOperand(2))
                            ),
                        ),
                    ),
                ),
            ),
            match_mode="exclusive",
        ),
    )
    buy = Node(
        "b",
        640,
        80,
        True,
        TradeNode(
            "trade", "buy", "fixed", ("u1",), TradeSizing("fixed_shares", ConstantValue(float(100), "shares")), RULE
        ),
    )

    valid_graph = Graph(
        (Node("t", -160, 80, True, TRG), sec_node, src1, src2, pos, union, diff, hits_route, buy),
        (
            Edge("ts0", "t", "start", "manual", "start", "start"),
            Edge("ts1", "t", "start", "s1", "start", "start"),
            Edge("ts2", "t", "start", "s2", "start", "start"),
            Edge("tsp", "t", "start", "pos", "start", "start"),
            Edge("e0", "manual", "out", "u", "in", "data"),
            Edge("e1", "s1", "out", "u", "in", "data"),
            Edge("e2", "s2", "out", "u", "in", "data"),
            Edge("dm", "u", "out", "d", "minuend", "data"),
            Edge("ds", "pos", "out", "d", "subtrahend", "data"),
            Edge("dr", "d", "out", "r", "in", "data"),
            Edge("rb", "r", "two_plus", "b", "in", "data"),
        ),
    )
    steps = analyze(valid_graph)
    union_step = next(s for s in steps if s.node.node_id == "u")
    assert union_step.source_strategies == frozenset({"niulai/a", "niulai/b"})
    assert union_step.has_strategy_hit_count is True

    no_source_graph = Graph(
        (Node("t", -160, 0, True, TRG), sec_node, hits_route),
        (
            Edge("ts0", "t", "start", "manual", "start", "start"),
            Edge("mr", "manual", "out", "r", "in", "data"),
        ),
    )
    with pytest.raises(Rejected) as no_src_exc:
        analyze(no_source_graph)
    assert no_src_exc.value.problem.node_id == "r"

    sell_no_holdings = Graph(
        (
            Node("t", -160, 0, True, TRG),
            src1,
            Node("sell", 160, 0, True, TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), RULE)),
        ),
        (
            Edge("ts1", "t", "start", "s1", "start", "start"),
            Edge("ss", "s1", "out", "sell", "in", "data"),
        ),
    )
    with pytest.raises(Rejected) as sell_exc:
        analyze(sell_no_holdings)
    assert sell_exc.value.problem.node_id == "sell" and sell_exc.value.problem.field == "edges"

    sell_diff_ok = Graph(
        (
            Node("t", -160, 0, True, TRG),
            pos,
            src1,
            diff,
            Node("sell", 480, 0, True, TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), RULE)),
        ),
        (
            Edge("tsp", "t", "start", "pos", "start", "start"),
            Edge("ts1", "t", "start", "s1", "start", "start"),
            Edge("pm", "pos", "out", "d", "minuend", "data"),
            Edge("ss", "s1", "out", "d", "subtrahend", "data"),
            Edge("dsell", "d", "out", "sell", "in", "data"),
        ),
    )
    analyze(sell_diff_ok)

    for bad_secs in (
        (),
        (Security("SH", "000001"),),
        (Security("SZ", "000001", "甲"), Security("SZ", "000001", "乙")),
    ):
        bad_graph = Graph((Node("bad", 0, 0, True, wf_contracts.SecuritiesNode("securities", bad_secs)),), ())
        with pytest.raises(Rejected) as bad_exc:
            analyze(bad_graph)
        assert bad_exc.value.problem.node_id == "bad" and bad_exc.value.problem.field == "securities"


def test_route_defaults_confirmation_field_operands_and_unit_scope_validation():
    from tradedag.kernel.types import Security
    from tradedag.workflow.graph import unit_ids

    default_rule = RouteRule(
        "r1",
        "满足",
        ConditionGroup(
            "all",
            (CompareCondition(wf_contracts.FieldOperand("market", "last"), Comparison("gt", ConstantOperand(10))),),
        ),
    )
    assert default_rule.confirmation == wf_contracts.ConfirmationRule()
    assert default_rule.pass_mode == "every_match"

    default_route = RouteNode("route", (default_rule,))
    assert default_route.match_mode == "exclusive"
    assert default_route.show_other is False
    assert default_route.show_incomputable is False
    assert default_route.unit_ids == ()

    bad_count_rule = RouteRule(
        "r1",
        "连续0次",
        default_rule.condition,
        confirmation=wf_contracts.ConfirmationRule("consecutive_count", count=0),
    )
    bad_dur_rule = RouteRule(
        "r1",
        "持续0秒",
        default_rule.condition,
        confirmation=wf_contracts.ConfirmationRule("duration_seconds", seconds=0),
    )
    sec_node = Node("secs", 0, 0, True, wf_contracts.SecuritiesNode("securities", (Security("SZ", "000001"),)))
    for bad_rule in (bad_count_rule, bad_dur_rule):
        bad_graph = Graph(
            (Node("t", -160, 0, True, TRG), sec_node, Node("r", 160, 0, True, RouteNode("route", (bad_rule,)))),
            (Edge("ts", "t", "start", "secs", "start", "start"), Edge("sr", "secs", "out", "r", "in", "data")),
        )
        with pytest.raises(Rejected) as exc:
            analyze(bad_graph)
        assert exc.value.problem.node_id == "r" and exc.value.problem.port_id == "r1"

    flat_cond = ConditionGroup(
        "all",
        (CompareCondition(wf_contracts.FieldOperand("position", "shares"), Comparison("eq", ConstantOperand(0))),),
    )
    no_unit_route = Node("r", 160, 0, True, RouteNode("route", (RouteRule("flat", "空仓", flat_cond),)))
    with pytest.raises(Rejected) as no_unit_exc:
        analyze(
            Graph(
                (Node("t", -160, 0, True, TRG), sec_node, no_unit_route),
                (Edge("ts", "t", "start", "secs", "start", "start"), Edge("sr", "secs", "out", "r", "in", "data")),
            )
        )
    assert no_unit_exc.value.problem.node_id == "r"

    scoped_route = RouteNode("route", (RouteRule("flat", "空仓", flat_cond),), unit_ids=("u1", "u2"))
    steps = analyze(
        Graph(
            (Node("t", -160, 0, True, TRG), sec_node, Node("r", 160, 0, True, scoped_route)),
            (Edge("ts", "t", "start", "secs", "start", "start"), Edge("sr", "secs", "out", "r", "in", "data")),
        )
    )
    route_step = next(s for s in steps if s.node.node_id == "r")
    assert route_step.context == "position"
    assert route_step.output_port("flat").holding_unit_ids == frozenset({"u1", "u2"})
    assert wf_contracts.node_ports(scoped_route)[1].port_id == "flat"
    assert set(unit_ids(scoped_route)) == {"u1", "u2"}

    fixed_cond = ConditionGroup(
        "all",
        (
            CompareCondition(
                wf_contracts.FieldOperand("position", "shares", unit_scope="fixed", unit_id="u1"),
                Comparison("eq", ConstantOperand(0)),
            ),
        ),
    )
    fixed_route = RouteNode("route", (RouteRule("fixed_flat", "甲空仓", fixed_cond),))
    fixed_steps = analyze(
        Graph(
            (Node("t", -160, 0, True, TRG), sec_node, Node("r", 160, 0, True, fixed_route)),
            (Edge("ts", "t", "start", "secs", "start", "start"), Edge("sr", "secs", "out", "r", "in", "data")),
        )
    )
    assert (
        next(s for s in fixed_steps if s.node.node_id == "r").output_port("fixed_flat").holding_unit_ids == frozenset()
    )
    assert unit_ids(fixed_route) == ("u1",)

    inc_route = RouteNode("route", (default_rule,), show_incomputable=True)
    const_rule = RouteRule(
        "c",
        "常量",
        ConditionGroup("all", (CompareCondition(ConstantOperand(1), Comparison("eq", ConstantOperand(1))),)),
    )
    lift_rule = RouteRule(
        "ok",
        "行情重判",
        ConditionGroup(
            "all",
            (CompareCondition(wf_contracts.FieldOperand("market", "last"), Comparison("gt", ConstantOperand(5))),),
        ),
    )
    buy_node = Node(
        "buy",
        480,
        0,
        True,
        TradeNode(
            "trade", "buy", "fixed", ("u1",), TradeSizing("fixed_shares", ConstantValue(float(100), "shares")), RULE
        ),
    )

    with pytest.raises(Rejected) as const_exc:
        analyze(
            Graph(
                (
                    Node("t", -160, 0, True, TRG),
                    sec_node,
                    Node("r1", 160, 0, True, inc_route),
                    Node("r2", 320, 0, True, RouteNode("route", (const_rule,))),
                    buy_node,
                ),
                (
                    Edge("ts", "t", "start", "secs", "start", "start"),
                    Edge("sr", "secs", "out", "r1", "in", "data"),
                    Edge("inc", "r1", "incomputable", "r2", "in", "data"),
                    Edge("rb", "r2", "c", "buy", "in", "data"),
                ),
            )
        )
    assert const_exc.value.problem.node_id == "buy"

    analyze(
        Graph(
            (
                Node("t", -160, 0, True, TRG),
                sec_node,
                Node("r1", 160, 0, True, inc_route),
                Node("r2", 320, 0, True, RouteNode("route", (lift_rule,))),
                buy_node,
            ),
            (
                Edge("ts", "t", "start", "secs", "start", "start"),
                Edge("sr", "secs", "out", "r1", "in", "data"),
                Edge("inc", "r1", "incomputable", "r2", "in", "data"),
                Edge("rb", "r2", "ok", "buy", "in", "data"),
            ),
        )
    )


def test_unit_ids_collects_fixed_unit_from_formula_condition_parameters() -> None:
    from tradedag.workflow.graph import unit_ids

    inp = InputSpec("day", "none", False, 1)
    nested_param = wf_contracts.FormulaOutputValue(
        FormulaUse(
            "inner",
            ("v",),
            {"nested_pos": wf_contracts.FieldOperand("position", "shares", unit_scope="fixed", unit_id="u_nested")},
            inp,
        ),
        "v",
    )
    fc = CompareCondition(
        FormulaOutputValue(
            FormulaUse(
                "outer",
                ("score",),
                {
                    "direct_pos": wf_contracts.FieldOperand(
                        "position", "shares", unit_scope="fixed", unit_id="u_direct"
                    ),
                    "nested": nested_param,
                },
                inp,
            ),
            "score",
        ),
        Comparison("gt", ConstantOperand(0)),
    )
    route = RouteNode("route", (RouteRule("p", "动态参数固定单元", ConditionGroup("all", (fc,))),))
    assert set(unit_ids(route)) == {"u_direct", "u_nested"}


def test_expression_referencing_constant_computed_field_cannot_lift_incomputable_guard() -> None:
    from tradedag.formula.models import ExpressionValue
    from tradedag.kernel.types import Security
    from tradedag.workflow.models import ComputedField, ComputeNode

    sec_node = Node("secs", 0, 0, True, wf_contracts.SecuritiesNode("securities", (Security("SZ", "000001"),)))
    default_rule = RouteRule(
        "m",
        "现价",
        ConditionGroup(
            "all",
            (CompareCondition(wf_contracts.FieldOperand("market", "last"), Comparison("gt", ConstantOperand(5))),),
        ),
    )
    inc_route = RouteNode("route", (default_rule,), show_incomputable=True)
    expr_rule = RouteRule(
        "e",
        "表达式重判",
        ConditionGroup("all", (CompareCondition(ExpressionValue("k + 1"), Comparison("gt", ConstantOperand(0))),)),
    )
    buy_node = Node(
        "buy",
        640,
        0,
        True,
        TradeNode(
            "trade", "buy", "fixed", ("u1",), TradeSizing("fixed_shares", ConstantValue(float(100), "shares")), RULE
        ),
    )

    const_compute = Node("c1", 320, 0, True, ComputeNode("compute", (ComputedField("k", ConstantOperand(42)),)))
    with pytest.raises(Rejected) as exc:
        analyze(
            Graph(
                (
                    Node("t", -160, 0, True, TRG),
                    sec_node,
                    Node("r1", 160, 0, True, inc_route),
                    const_compute,
                    Node("r2", 480, 0, True, RouteNode("route", (expr_rule,))),
                    buy_node,
                ),
                (
                    Edge("ts", "t", "start", "secs", "start", "start"),
                    Edge("sr", "secs", "out", "r1", "in", "data"),
                    Edge("rc", "r1", "incomputable", "c1", "in", "data"),
                    Edge("cr", "c1", "out", "r2", "in", "data"),
                    Edge("rb", "r2", "e", "buy", "in", "data"),
                ),
            )
        )
    assert exc.value.problem.node_id == "buy"

    real_compute = Node(
        "c1",
        320,
        0,
        True,
        ComputeNode("compute", (ComputedField("k", wf_contracts.FieldOperand("market", "last")),)),
    )
    analyze(
        Graph(
            (
                Node("t", -160, 0, True, TRG),
                sec_node,
                Node("r1", 160, 0, True, inc_route),
                real_compute,
                Node("r2", 480, 0, True, RouteNode("route", (expr_rule,))),
                buy_node,
            ),
            (
                Edge("ts", "t", "start", "secs", "start", "start"),
                Edge("sr", "secs", "out", "r1", "in", "data"),
                Edge("rc", "r1", "incomputable", "c1", "in", "data"),
                Edge("cr", "c1", "out", "r2", "in", "data"),
                Edge("rb", "r2", "e", "buy", "in", "data"),
            ),
        )
    )


def test_watchlist_write_capture_fields_must_exist_upstream():
    compute_node = Node(
        "c1",
        200,
        0,
        True,
        wf_contracts.ComputeNode(
            "compute", (wf_contracts.ComputedField("early_strength", wf_contracts.FieldOperand("market", "last")),)
        ),
    )
    base_nodes = (
        Node("t", 0, 0, True, TRG),
        Node("src", 100, 0, True, SRC),
        compute_node,
    )
    base_edges = (
        Edge("e1", "t", "start", "src", "start", "start"),
        Edge("e2", "src", "out", "c1", "in", "data"),
        Edge("e3", "c1", "out", "wr", "in", "data"),
    )

    valid = Graph(
        (
            *base_nodes,
            Node(
                "wr",
                300,
                0,
                True,
                wf_contracts.WatchlistWriteNode("watchlist_write", "wl-1", "add", False, ("early_strength",)),
            ),
        ),
        base_edges,
    )
    analyze(valid)

    missing_graph = Graph(
        (
            *base_nodes,
            Node(
                "wr",
                300,
                0,
                True,
                wf_contracts.WatchlistWriteNode("watchlist_write", "wl-1", "add", False, ("missing_field",)),
            ),
        ),
        base_edges,
    )
    with pytest.raises(Rejected) as caught:
        analyze(missing_graph)
    assert (caught.value.problem.node_id, caught.value.problem.field) == ("wr", "capture_fields")
    assert "missing_field" in caught.value.problem.message

    remove_graph = Graph(
        (
            *base_nodes,
            Node(
                "wr",
                300,
                0,
                True,
                wf_contracts.WatchlistWriteNode("watchlist_write", "wl-1", "remove", False, ("missing_field",)),
            ),
        ),
        base_edges,
    )
    analyze(remove_graph)
