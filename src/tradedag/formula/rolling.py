from __future__ import annotations

import math
from bisect import bisect_left, bisect_right, insort
from collections import deque
from collections.abc import Sequence
from dataclasses import replace
from statistics import stdev

from tradedag_sdk.types import Problem

type Cell = float | Problem

_SUM_OPS = frozenset({"SUM", "MA", "STD"})
_EXTREMA_OPS = frozenset({"HHV", "LLV"})
_RANK_OPS = frozenset({"HOD", "LOD"})
_STD_CANCELLATION_RATIO = 1e-12


def _is_sum_op(op: str) -> bool:
    return op in _SUM_OPS


def _rebuild_interval_due(op: str, index: int, period: int) -> bool:
    return _is_sum_op(op) and index % period == 0


def _std_cancellation_is_severe(variance: float, square_sum: float, correction: float) -> bool:
    return variance <= _STD_CANCELLATION_RATIO * max(abs(square_sum), abs(correction))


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
    线性扫描固定窗口；STD 分母为 N-1，按周期重新定中心，严重抵消时使用稳定参考算法；HOD/LOD 返回 1 至 N 的高低值名次。
    """
    result: list[Cell] = []
    errors: deque[tuple[int, Problem]] = deque()
    missing: deque[tuple[int, Problem]] = deque()
    extrema: deque[tuple[int, float]] = deque()
    ordered: list[float] = []
    warmup = replace(where, code="warmup_short", message="尚无完整前置窗口")
    overflow = replace(where, code="overflow", message="双精度结果不是有限值")
    total, squares = _Sum(), _Sum()
    origin = 0.0
    count = 0
    for i, current in enumerate(source):
        start = max(0, i + 1 - period)
        if i >= period:
            old = source[i - period]
            if isinstance(old, float):
                count -= bool(old)
                if _is_sum_op(op):
                    value = old - origin if op == "STD" else old
                    total.add(-value)
                    if op == "STD":
                        squares.add(-(value * value))
                elif op in _RANK_OPS:
                    del ordered[bisect_left(ordered, old)]
        if isinstance(current, Problem):
            (missing if current.code == "missing_input" else errors).append((i, current))
        else:
            count += bool(current)
            if _is_sum_op(op):
                value = current - origin if op == "STD" else current
                total.add(value)
                if op == "STD":
                    squares.add(value * value)
            elif op in _RANK_OPS:
                insort(ordered, current)
            if op in _EXTREMA_OPS:
                while extrema and (extrema[-1][1] < current if op == "HHV" else extrema[-1][1] > current):
                    extrema.pop()
                extrema.append((i, current))
        for queue in (errors, missing, extrema):
            while queue and queue[0][0] < start:
                queue.popleft()
        if _rebuild_interval_due(op, i, period):
            total, squares = _Sum(), _Sum()
            numbers = [v for v in source[start : i + 1] if isinstance(v, float)]
            if op == "STD":
                origin = numbers[0] if numbers else 0.0
            for number in numbers:
                value = number - origin if op == "STD" else number
                total.add(value)
                if op == "STD":
                    squares.add(value * value)
        if missing or errors:
            result.append((missing or errors)[0][1])
            continue
        if i + 1 < period:
            result.append(warmup)
            continue
        if op == "COUNT":
            value = float(count)
        elif op in _EXTREMA_OPS:
            value = extrema[0][1]
        elif op in _RANK_OPS:
            assert isinstance(current, float)
            value = float(
                bisect_right(ordered, current) if op == "LOD" else len(ordered) - bisect_left(ordered, current)
            )
        elif op == "STD":
            square_sum = squares.value()
            correction = total.value() / period * total.value()
            variance = (square_sum - correction) / (period - 1)
            if square_sum == correction == 0:
                value = 0.0
            elif _std_cancellation_is_severe(variance, square_sum, correction):
                value = stdev(v for v in source[start : i + 1] if isinstance(v, float))
            else:
                value = math.sqrt(variance)
        else:
            value = total.value()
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


def expanding_rank(op: str, source: Sequence[Cell], where: Problem) -> list[Cell]:
    """
    计算从窗口首个有效值起到当前的高值名次（HOD）或低值名次（LOD），同值按出现先后计入。
    """
    ordered: list[float] = []
    result: list[Cell] = []
    warmup = replace(where, code="warmup_short", message="尚无完整前置窗口")
    seeded = False
    poisoned: Problem | None = None
    for cell in source:
        if not seeded and isinstance(cell, Problem) and cell.code == "warmup_short":
            result.append(warmup)
            continue
        seeded = True
        if isinstance(cell, Problem):
            if poisoned is None or (cell.code == "missing_input" and poisoned.code != "missing_input"):
                poisoned = cell
            result.append(poisoned)
            continue
        if poisoned is not None:
            result.append(poisoned)
            continue
        insort(ordered, cell)
        rank = bisect_right(ordered, cell) if op == "LOD" else len(ordered) - bisect_left(ordered, cell)
        result.append(float(rank))
    return result
