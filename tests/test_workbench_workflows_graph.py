from dataclasses import replace
from datetime import time

import pytest

from contracts.common import Rejected
from contracts.data import InputSpec
from contracts.formulas import FormulaUse
from contracts.workflows import (
    BuyNode,
    Comparison,
    Edge,
    FilterNode,
    FormulaCondition,
    Graph,
    Node,
    PositionsNode,
    Pricing,
    ScalarCondition,
    SellNode,
    SetNode,
    SortNode,
    SortTerm,
    SourceNode,
    TakeNode,
    TradeRule,
    Window,
)
from scheduler.graph import analyze

SRC = SourceNode("source", "s")
POS = PositionsNode("positions", ("unit",))
RULE = TradeRule(1, Pricing("ask", rank=1))
VALUE = FormulaUse("f", ("out",), {}, InputSpec("day", "none", False, 1))
SORT = SortNode("sort", "single", (SortTerm(VALUE, "descending", 1),))
JOIN = SetNode("set", "union", None)
KEEP = TakeNode("take", 1)


@pytest.mark.parametrize(
    ("configs", "connections", "node", "edge"),
    [
        ((SRC, POS, JOIN), ((0, 2), (1, 2)), "2", None),
        ((SRC, SellNode("sell", RULE)), ((0, 1),), "1", None),
        ((POS, BuyNode("buy", "unit", RULE)), ((0, 1),), "1", None),
        ((SRC, BuyNode("buy", "unit", RULE), KEEP), ((0, 1), (1, 2)), None, "e1"),
        ((KEEP, KEEP), ((0, 1), (1, 0)), "0", None),
        ((SRC, KEEP), ((0, 1), (0, 1)), None, "e1"),
        ((SRC, KEEP), ((0, 2),), None, "e0"),
        ((SRC, KEEP, SORT), ((0, 1), (0, 2), (1, 2)), "2", None),
        ((SRC, SRC, SetNode("set", "difference", "absent")), ((0, 2), (1, 2)), "2", None),
        ((PositionsNode("positions", ()),), (), "0", None),
        (
            (SRC, SORT, SRC, JOIN, FilterNode("filter", (ScalarCondition("score", Comparison("gt", 0, None)),), "all")),
            ((0, 1), (1, 3), (2, 3), (3, 4)),
            "4",
            None,
        ),
        ((SRC, SortNode("sort", "weighted", (SortTerm(VALUE, "ascending", 0),))), ((0, 1),), "1", None),
        ((SRC, SortNode("sort", "weighted", (SortTerm(VALUE, "ascending", -1),))), ((0, 1),), "1", None),
        ((SRC, TakeNode("take", -1)), ((0, 1),), "1", None),
    ],
)
def test_graph_rejects_invalid_configuration_at_its_origin(configs, connections, node, edge):
    g = Graph(
        tuple(Node(str(i), 0, 0, True, c) for i, c in enumerate(configs)),
        tuple(Edge(f"e{i}", str(a), str(b)) for i, (a, b) in enumerate(connections)),
    )
    with pytest.raises(Rejected) as caught:
        analyze(g)
    assert (caught.value.problem.node_id, caught.value.problem.edge_id) == (node, edge) and caught.value.problem.field


def test_take_zero_is_a_valid_empty_selection():
    g = Graph(
        (Node("0", 0, 0, True, SRC), Node("1", 0, 0, True, TakeNode("take", 0))),
        (Edge("e0", "0", "1"),),
    )
    analyze(g)


@pytest.mark.parametrize(
    ("windows", "interval", "daily"),
    [
        ((Window(time(9), time(10)), Window(time(9, 50), time(11))), 10, ()),
        ((Window(time(9), time(10)),), None, (time(10),)),
        ((Window(time(9), time(10)),), 20, (time(9),)),
    ],
)
def test_invalid_automatic_schedule(windows, interval, daily):
    with pytest.raises(Rejected):
        analyze(Graph((), (), windows, interval, daily))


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
    config = FilterNode("filter", (FormulaCondition(use, comparisons, "all"),), "all")
    graph = Graph((Node("src", 0, 0, True, SRC), Node("filter", 0, 0, True, config)), (Edge("e", "src", "filter"),))
    with pytest.raises(Rejected) as caught:
        analyze(graph)
    assert (caught.value.problem.node_id, caught.value.problem.field) == ("filter", "comparisons")


def test_sort_term_cannot_implicitly_choose_one_of_multiple_outputs():
    config = SortNode("sort", "single", (SortTerm(replace(VALUE, outputs=("甲", "乙")), "descending", 1),))
    graph = Graph((Node("src", 0, 0, True, SRC), Node("sort", 0, 0, True, config)), (Edge("e", "src", "sort"),))
    with pytest.raises(Rejected) as caught:
        analyze(graph)
    assert caught.value.problem.node_id == "sort"
