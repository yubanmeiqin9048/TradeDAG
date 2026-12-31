from pydantic import TypeAdapter

from tradedag.formula.models import ConstantValue, FieldRefValue
from tradedag.workflow.models import CompareCondition, Comparison, ConditionGroup


def test_condition_group_parses_nested_comparison() -> None:
    comparison = {
        "kind": "compare",
        "left": {"kind": "field", "namespace": "sort", "field": "rank"},
        "comparison": {"operator": "le", "threshold": {"kind": "constant", "value": 3}},
    }
    group = TypeAdapter(ConditionGroup).validate_python(
        {"kind": "group", "items": [{"kind": "group", "combine": "any", "items": [comparison]}]}
    )

    expected = CompareCondition(FieldRefValue("sort", "rank"), Comparison("le", ConstantValue(3)))
    assert group == ConditionGroup("all", (ConditionGroup("any", (expected,)),))
