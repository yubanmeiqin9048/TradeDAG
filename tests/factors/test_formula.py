"""
通过公开解析和求值边界，以手算常量核对语言与不可计算语义。
"""

import pytest

from contracts.formulas import FormulaDefinition, FormulaError, FormulaOutput, FormulaTrial
from factors.formula import compile_formula, evaluate_formula


def test_selected_output_uses_dependency_closure_and_logic_has_numeric_semantics() -> None:
    definition = FormulaDefinition(
        name="依赖闭包",
        source="坏值:1/0;\n结果:基数=7 AND NOT 0 OR 0;\n基数:=1+2*3;",
        outputs=[FormulaOutput(name="坏值", kind="number"), FormulaOutput(name="结果", kind="signal")],
    )
    compiled = compile_formula(definition)
    assert evaluate_formula(compiled, FormulaTrial(output="结果")).value == 1
    with pytest.raises(FormulaError) as failure:
        evaluate_formula(compiled, FormulaTrial(output="坏值"))
    assert failure.value.diagnostic.code == "division_by_zero"
    assert (failure.value.diagnostic.line, failure.value.diagnostic.column) == (1, 5)
    assert failure.value.diagnostic.output == "坏值"


@pytest.mark.parametrize(
    ("source", "value"),
    [
        ("中间:=-2; -(中间+1)*4/2", 2),
        ("1+2*3=7 AND 2<>3;", 1),
        ("NOT (1<=0) AND -2 OR 0", 1),
        (".5+1.5e1>=15.5", 1),
        ("1<2 AND 3>2 AND 2<=2 AND 2>=2", 1),
        ("0 OR 0 AND 1", 0),
    ],
)
def test_trailing_expression_is_the_single_explicit_output(source: str, value: float) -> None:
    definition = FormulaDefinition(name="单表达式", source=source, outputs=[FormulaOutput(name="选股", kind="number")])
    assert evaluate_formula(compile_formula(definition), FormulaTrial(output="选股")).value == value


@pytest.mark.parametrize(
    ("source", "kind", "code"),
    [
        ("2", "signal", "invalid_signal"),
        ("1e308*10", "number", "overflow"),
        ("0 AND (1/0)", "signal", "division_by_zero"),
        ("1 OR (1/0)", "signal", "division_by_zero"),
    ],
)
def test_invalid_selected_value_is_never_coerced_to_a_signal(source: str, kind: str, code: str) -> None:
    definition = FormulaDefinition.model_validate(
        {"name": "失败语义", "source": source, "outputs": [{"name": "结果", "kind": kind}]}
    )
    with pytest.raises(FormulaError) as failure:
        evaluate_formula(compile_formula(definition), FormulaTrial(output="结果"))
    assert failure.value.diagnostic.code == code


@pytest.mark.parametrize(
    "change", [{"default": 0}, {"default": 2.5}, {"minimum": 11}, {"maximum": 1}, {"name": "AND"}, {"name": "bad-name"}]
)
def test_parameter_declaration_must_have_a_valid_name_type_default_and_range(change: dict[str, object]) -> None:
    definition = FormulaDefinition.model_validate(
        {
            "name": "参数校验",
            "source": "结果:N+1;",
            "parameters": [{"name": "N", "type": "integer", "default": 2, "minimum": 1, "maximum": 10, **change}],
            "outputs": [{"name": "结果", "kind": "number"}],
        }
    )
    with pytest.raises(FormulaError) as failure:
        compile_formula(definition)
    assert failure.value.diagnostic.code == "parameter"
    assert failure.value.diagnostic.field is not None


@pytest.mark.parametrize("parameters", [{"N": 0}, {"N": 2.5}, {"unknown": 2}])
def test_actual_parameters_are_checked_before_evaluation(parameters: dict[str, int | float]) -> None:
    definition = FormulaDefinition.model_validate(
        {
            "name": "参数",
            "source": "结果:N;",
            "parameters": [{"name": "N", "type": "integer", "default": 2, "minimum": 1, "maximum": 10}],
            "outputs": [{"name": "结果", "kind": "number"}],
        }
    )
    with pytest.raises(FormulaError) as failure:
        evaluate_formula(compile_formula(definition), FormulaTrial(output="结果", parameters=parameters))
    assert failure.value.diagnostic.code == "parameter"


def test_missing_output_and_excessive_nesting_return_diagnostics() -> None:
    definition = FormulaDefinition(name="输出", source="结果:7;", outputs=[FormulaOutput(name="结果", kind="number")])
    with pytest.raises(FormulaError) as failure:
        evaluate_formula(compile_formula(definition), FormulaTrial(output="不存在"))
    assert failure.value.diagnostic.code == "output"
    with pytest.raises(FormulaError) as failure:
        compile_formula(definition.model_copy(update={"source": "(" * 1500 + "1" + ")" * 1500}))
    assert failure.value.diagnostic.code == "complexity"
