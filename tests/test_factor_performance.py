"""
优化后的公式以独立窗口参考值、异常传播和工作量边界验收，不用机器耗时作为测试阈值。
"""

from dataclasses import replace
from random import Random
from statistics import stdev

import pytest

from contracts.common import Problem, Rejected
from contracts.formulas import Definition, Output, Parameter
from factors import engine, validation
from factors.rolling import Cell, longcross, rolling
from tests.test_workbench_formula_engine import expression, fixture

WHERE = Problem("missing_input", "测试输入", formula_id="rolling")


def _error(values: list[Cell]) -> Problem | None:
    errors = [v for v in values if isinstance(v, Problem)]
    return next((v for v in errors if v.code == "missing_input"), errors[0] if errors else None)


@pytest.mark.parametrize("op", ["MA", "SUM", "COUNT", "HHV", "LLV", "STD"])
@pytest.mark.parametrize("period", [2, 19, 80])
def test_rolling_matches_independent_windows_with_recoverable_errors(op: str, period: int) -> None:
    random = Random(87)
    values: list[Cell] = [random.uniform(-100, 100) if i % 4 else 0.0 for i in range(260)]
    values[0] = replace(WHERE, code="warmup_short", message="表达式预热")
    values[45] = replace(WHERE, code="division_by_zero", message="除零")
    values[48] = WHERE
    values[49] = replace(WHERE, column=9)
    actual = rolling(op, values, period, WHERE)
    for i, value in enumerate(actual):
        window = values[max(0, i + 1 - period) : i + 1]
        if error := _error(window):
            assert value == error
        elif i + 1 < period:
            assert isinstance(value, Problem) and value.code == "warmup_short"
        else:
            numbers = [v for v in window if isinstance(v, float)]
            expected = {
                "MA": sum(numbers) / period,
                "SUM": sum(numbers),
                "COUNT": sum(bool(v) for v in numbers),
                "HHV": max(numbers),
                "LLV": min(numbers),
                "STD": stdev(numbers),
            }[op]
            assert value == pytest.approx(expected, abs=1e-10, rel=1e-12)


@pytest.mark.parametrize(
    "base,step", [(1e12, 0.001), (1e-100, 1e-105), (0.0, 1e-160), (0.0, 1e-200), (0.0, 1e307), (12.0, 0.0)]
)
def test_std_keeps_sample_variance_for_large_offsets_and_tiny_spreads(base: float, step: float) -> None:
    values = [base + (i % 7) * step for i in range(250)]
    result = rolling("STD", values, 20, WHERE)
    for i in range(19, len(values)):
        assert result[i] == pytest.approx(stdev(values[i - 19 : i + 1]), rel=1e-10, abs=0)


@pytest.mark.parametrize("op", ["SUM", "MA"])
def test_rolling_recovers_after_overflow_leaves_window(op: str) -> None:
    values = [1e308, 1e308, 1.0, 2.0, 3.0, 4.0]
    result = rolling(op, values, 2, WHERE)
    assert isinstance(result[1], Problem) and result[1].code == "overflow"
    assert result[-1] == (7 if op == "SUM" else 3.5)


def test_longcross_matches_strict_window_and_left_to_right_error_priority() -> None:
    random = Random(41)
    left: list[Cell] = [random.choice([0.0, 1.0, 2.0]) for _ in range(160)]
    right: list[Cell] = [1.0] * len(left)
    left[30] = replace(WHERE, code="division_by_zero")
    right[31] = replace(WHERE, column=20)
    left[33] = replace(WHERE, column=4)
    for n in (1, 5, 30):
        for i, value in enumerate(longcross(left, right, n, WHERE)):
            if i < n:
                assert isinstance(value, Problem) and value.code == "warmup_short"
            elif error := _error([*left[i - n : i + 1], *right[i - n : i + 1]]):
                assert value == error
            else:
                a = [v for v in left[i - n : i + 1] if isinstance(v, float)]
                b = [v for v in right[i - n : i + 1] if isinstance(v, float)]
                assert value == float(a[-1] > b[-1] and all(x < y for x, y in zip(a[:-1], b[:-1], strict=True)))


def test_compiled_plan_is_shared_but_parameters_definitions_and_results_are_not(monkeypatch) -> None:
    definition = Definition(
        "cache-test", "缓存测试", "结果:C*N;", (Parameter("N", "integer", 1, 1, 10),), (Output("结果", "number"),)
    )
    snapshot, inputs = fixture(definition, "结果", 20)
    calls = []
    compile_definition = validation._compile

    def compile_once(definition, parameters):
        calls.append(parameters.copy())
        return compile_definition(definition, parameters)

    monkeypatch.setattr(validation, "_compile", compile_once)
    plans = validation.select(definition, snapshot.use)
    plans.clear()
    assert engine.evaluate(snapshot, inputs) == {"结果": 12}
    assert len(calls) == 1
    assert inputs.history
    changed = replace(
        inputs, history=replace(inputs.history, bars=tuple(replace(b, close=20) for b in inputs.history.bars))
    )
    assert engine.evaluate(snapshot, changed) == {"结果": 20}
    snapshot.use.parameters["N"] = 2
    assert engine.evaluate(snapshot, inputs) == {"结果": 24}
    assert len(calls) == 2
    assert engine.evaluate(replace(snapshot, definition=replace(definition, text="结果:C+N;")), inputs) == {"结果": 14}
    assert len(calls) == 3
    snapshot.use.parameters["N"] = True
    with pytest.raises(Rejected):
        engine.evaluate(snapshot, inputs)


@pytest.mark.parametrize("attribute,value", [("window", 1.0), ("window", True), ("include_in_progress", 0)])
def test_plan_cache_cannot_bypass_input_type_validation(attribute: str, value: object) -> None:
    snapshot, inputs = expression("结果:C;", 1)
    engine.evaluate(snapshot, inputs)
    invalid = replace(snapshot.use.inputs, **{attribute: value})
    with pytest.raises(Rejected):
        engine.evaluate(replace(snapshot, use=replace(snapshot.use, inputs=invalid)), inputs)


@pytest.mark.parametrize(
    "text,width",
    [("结果:MA(C,20);", 20), ("结果:EMA(C,20);", 500), ("结果:SUM(C,0);", 500), ("结果:BARSCOUNT(C);", 500)],
)
def test_finite_windows_trim_work_but_recursive_windows_remain_complete(monkeypatch, text: str, width: int) -> None:
    snapshot, inputs = expression(text, 500)
    widths = []
    compute = engine._compute

    def counted(node, args, count, where):
        widths.append(count)
        return compute(node, args, count, where)

    monkeypatch.setattr(engine, "_compute", counted)
    engine.evaluate(snapshot, inputs)
    assert max(widths) == width


def test_duplicate_fields_share_the_same_numeric_column(monkeypatch) -> None:
    snapshot, inputs = expression("结果:EMA(C,3)+EMA(CLOSE,5);", 100)
    columns = []
    compute = engine._compute

    def counted(node, args, count, where):
        if node.op == "EMA":
            columns.append(args[0])
        return compute(node, args, count, where)

    monkeypatch.setattr(engine, "_compute", counted)
    engine.evaluate(snapshot, inputs)
    assert columns[0] is columns[1]
