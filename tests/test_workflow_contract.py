from pydantic import TypeAdapter

from contracts.workflows import CompareCondition, Comparison, ConditionGroup, ConstantOperand, ScalarOperand


def test_condition_group_parses_nested_comparison() -> None:
    comparison = {
        "kind": "compare",
        "left": {"kind": "scalar", "value": "rank"},
        "comparison": {"operator": "le", "threshold": {"kind": "constant", "value": 3}},
    }
    group = TypeAdapter(ConditionGroup).validate_python(
        {"kind": "group", "items": [{"kind": "group", "combine": "any", "items": [comparison]}]}
    )

    expected = CompareCondition(ScalarOperand("rank"), Comparison("le", ConstantOperand(3)))
    assert group == ConditionGroup("all", (ConditionGroup("any", (expected,)),))
