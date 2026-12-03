"""
固定周期滚动运算；错误随窗口移出，缺字段优先于计算错误，预热不足最后判断。
"""

import math
import sys
from collections import deque
from collections.abc import Sequence
from dataclasses import replace
from statistics import stdev

from contracts.common import Problem

type Cell = float | Problem

_MIN_NORMAL_ROOT = math.sqrt(sys.float_info.min)


class _Sum:
    def __init__(self) -> None:
        self.total = 0.0
        self.correction = 0.0

    def add(self, value: float) -> None:
        total = self.total + value
        self.correction += (
            (self.total - total) + value if abs(self.total) >= abs(value) else (value - total) + self.total
        )
        self.total = total

    def value(self) -> float:
        return self.total + self.correction


def rolling(op: str, source: Sequence[Cell], period: int, where: Problem) -> list[Cell]:
    """
    线性扫描固定窗口；STD 分母为 N-1，按周期重新定中心，严重抵消时使用稳定参考算法。
    """
    result: list[Cell] = []
    errors: deque[tuple[int, Problem]] = deque()
    missing: deque[tuple[int, Problem]] = deque()
    extrema: deque[tuple[int, float]] = deque()
    warmup = replace(where, code="warmup_short", message="尚无完整前置窗口")
    overflow = replace(where, code="overflow", message="双精度结果不是有限值")
    total, squares = _Sum(), _Sum()
    origin = 0.0
    small_squares = False
    count = 0
    for i, current in enumerate(source):
        start = max(0, i + 1 - period)
        if i >= period:
            old = source[i - period]
            if isinstance(old, float):
                count -= bool(old)
                if op in {"SUM", "MA", "STD"}:
                    value = old - origin if op == "STD" else old
                    total.add(-value)
                    if op == "STD":
                        squares.add(-(value * value))
        if isinstance(current, Problem):
            (missing if current.code == "missing_input" else errors).append((i, current))
        else:
            count += bool(current)
            if op in {"SUM", "MA", "STD"}:
                value = current - origin if op == "STD" else current
                total.add(value)
                if op == "STD":
                    squares.add(value * value)
                    small_squares |= 0 < abs(value) < _MIN_NORMAL_ROOT
            if op in {"HHV", "LLV"}:
                while extrema and (extrema[-1][1] < current if op == "HHV" else extrema[-1][1] > current):
                    extrema.pop()
                extrema.append((i, current))
        for queue in (errors, missing, extrema):
            while queue and queue[0][0] < start:
                queue.popleft()
        # 每 N 根重建一次，限制删除误差；总重建工作量仍与输入长度成正比。
        if op in {"SUM", "MA", "STD"} and (i % period == 0 or not math.isfinite(total.value())):
            total, squares = _Sum(), _Sum()
            small_squares = False
            numbers = [v for v in source[start : i + 1] if isinstance(v, float)]
            if op == "STD":
                origin = numbers[0] if numbers else 0.0
            for number in numbers:
                value = number - origin if op == "STD" else number
                total.add(value)
                if op == "STD":
                    squares.add(value * value)
                    small_squares |= 0 < abs(value) < _MIN_NORMAL_ROOT
        if missing or errors:
            result.append((missing or errors)[0][1])
            continue
        if i + 1 < period:
            result.append(warmup)
            continue
        if op == "COUNT":
            value = float(count)
        elif op in {"HHV", "LLV"}:
            value = extrema[0][1]
        elif op == "STD":
            square_sum = squares.value()
            correction = total.value() / period * total.value()
            variance = (square_sum - correction) / (period - 1)
            # 平方进入次正规范围时可能失去有效位，甚至把非零波动压成零。
            if small_squares:
                value = stdev(v for v in source[start : i + 1] if isinstance(v, float))
            elif square_sum == correction == 0:
                value = 0.0
            elif not math.isfinite(variance) or variance <= 1e-12 * max(abs(square_sum), abs(correction)):
                value = stdev(v for v in source[start : i + 1] if isinstance(v, float))
            else:
                value = math.sqrt(variance)
        else:
            value = total.value()
            if not math.isfinite(value):
                # 极大数的中间溢出不能污染之后的有限窗口，也保留原来 sum 的溢出口径。
                value = sum(v for v in source[start : i + 1] if isinstance(v, float))
            if op == "MA":
                value /= period
        result.append(value if math.isfinite(value) else overflow)
    return result


def longcross(left: Sequence[Cell], right: Sequence[Cell], period: int, where: Problem) -> list[Cell]:
    """
    用最近一次非严格小于的位置判断连续区间；两侧缺字段按原左后右顺序定位。
    """
    warmup = replace(where, code="warmup_short", message="尚无完整前置窗口")
    queues: list[deque[tuple[int, Problem]]] = [deque() for _ in range(4)]
    result: list[Cell] = []
    last_false = -1
    for i, (a, b) in enumerate(zip(left, right, strict=True)):
        for side, value in enumerate((a, b)):
            if isinstance(value, Problem):
                queues[side + (0 if value.code == "missing_input" else 2)].append((i, value))
        for queue in queues:
            while queue and queue[0][0] < i - period:
                queue.popleft()
        if i < period:
            result.append(warmup)
        elif error := next((q[0][1] for q in queues if q), None):
            result.append(error)
        else:
            assert isinstance(a, float) and isinstance(b, float)
            result.append(float(a > b and last_false < i - period))
        if isinstance(a, float) and isinstance(b, float) and a >= b:
            last_false = i
    return result
