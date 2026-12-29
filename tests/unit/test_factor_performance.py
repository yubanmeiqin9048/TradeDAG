from dataclasses import replace
from random import Random
from statistics import stdev

import pytest

from tradedag.formula.rolling import Cell, longcross, rolling
from tradedag.kernel.types import Problem

WHERE = Problem("missing_input", "测试输入", formula_id="rolling")


def _error(values: list[Cell]) -> Problem | None:
    errors = [v for v in values if isinstance(v, Problem)]
    return next((v for v in errors if v.code == "missing_input"), errors[0] if errors else None)


@pytest.mark.parametrize("op", ["MA", "SUM", "COUNT", "HHV", "LLV", "STD", "HOD", "LOD"])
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
                "HOD": float(sum(v >= numbers[-1] for v in numbers)),
                "LOD": float(sum(v <= numbers[-1] for v in numbers)),
            }[op]
            assert value == pytest.approx(expected, abs=1e-10, rel=1e-12)


@pytest.mark.parametrize("base,step", [(1e12, 0.001), (10.0, 0.01), (12.0, 0.0)])
def test_std_keeps_sample_variance_for_large_offsets_and_tiny_spreads(base: float, step: float) -> None:
    values = [base + (i % 7) * step for i in range(250)]
    result = rolling("STD", values, 20, WHERE)
    for i in range(19, len(values)):
        assert result[i] == pytest.approx(stdev(values[i - 19 : i + 1]), rel=1e-10, abs=0)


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
