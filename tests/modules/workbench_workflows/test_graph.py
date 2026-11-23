from datetime import time

import pytest

from contracts.workbench.common import Rejected
from contracts.workbench.data import InputSpec
from contracts.workbench.formulas import FormulaUse
from contracts.workbench.workflows import (
    BuyNode,
    Condition,
    Edge,
    FilterNode,
    Graph,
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
    Window,
)
from scheduler.workbench.graph import analyze

SRC = SourceNode("source", "s", None)
POS = PositionsNode("positions", ("unit",))
RULE = TradeRule(1, Pricing("ask", rank=1))
VALUE = FormulaUse("f", "out", {}, InputSpec("day", "none", False, 1))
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
            (SRC, SORT, SRC, JOIN, FilterNode("filter", (Condition("score", "gt", 0),), "all")),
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
