"""
按选定输出求值，输入已由调用方固定；此模块不读取数据库、不采集行情。
"""

import math
import operator
from collections.abc import Callable, Iterator, Sequence
from dataclasses import replace
from datetime import timedelta
from itertools import repeat
from typing import overload

from contracts.common import PositionKey, Problem, Rejected
from contracts.data import Bar
from contracts.formulas import FormulaInputs, FormulaSnapshot, FormulaUse
from factors.language import EVENT_FUNCTIONS

from .language import CURRENT, FACTS, HISTORY, POSITION, TEXT_FUNCTIONS, Expr
from .rolling import Cell, longcross, rolling
from .validation import Selection, select

BINARY: dict[str, Callable[[float, float], float]] = {
    "OR": lambda a, b: bool(a or b),
    "+": operator.add,
    "<": operator.lt,
    ">=": operator.ge,
    "<=": operator.le,
    "<>": operator.ne,
    "MIN": min,
    "MAX": max,
    "AND": lambda a, b: bool(a and b),
    ">": operator.gt,
    "-": operator.sub,
    "*": operator.mul,
    "/": operator.truediv,
    "=": operator.eq,
}


UNARY: dict[str, Callable[[float], float]] = {
    "ABS": abs,
    "unary-": operator.neg,
    "unary+": operator.pos,
    "unaryNOT": operator.not_,
}


class _Constant(Sequence[Cell]):
    def __init__(self, value: Cell, width: int) -> None:
        self.value = value
        self.width = width

    def __len__(self) -> int:
        return self.width

    def __iter__(self) -> Iterator[Cell]:
        return repeat(self.value, self.width)

    @overload
    def __getitem__(self, index: int) -> Cell: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[Cell]: ...

    def __getitem__(self, index: int | slice) -> Cell | Sequence[Cell]:
        if isinstance(index, slice):
            return _Constant(self.value, len(range(*index.indices(self.width))))
        if not -self.width <= index < self.width:
            raise IndexError(index)
        return self.value


def _invalid(cells: Sequence[Cell]) -> Problem | None:
    # 缺行情字段是依赖读取失败，不能被同一子表达式的除零遮盖，再由外层 IF 忽略。
    first = None
    for cell in cells:
        if isinstance(cell, Problem):
            if cell.code == "missing_input":
                return cell
            first = first or cell
    return first


def _compute(node: Expr, args: list[Sequence[Cell]], width: int, where: Problem) -> list[Cell]:
    op = node.op
    first = args[0]
    if op in {"MA", "COUNT", "HHV", "LLV", "STD"} or (
        op == "SUM" and node.args[1].value is not None and node.args[1].value > 0
    ):
        return rolling(op, first, int(node.args[1].value or 0), where)
    if op == "LONGCROSS":
        return longcross(first, args[1], int(node.args[2].value or 0), where)
    result: list[Cell] = []
    warmup = replace(where, code="warmup_short", message="尚无完整前置窗口")
    zero = replace(where, code="division_by_zero", message="除数为零")
    overflow = replace(where, code="overflow", message="双精度结果不是有限值")
    # 运算分派放在序列循环外；正常数值直接计算，不为每格构造 row 和 numbers。
    if op in BINARY:
        operation = BINARY[op]
        for left, right in zip(first, args[1], strict=True):
            if isinstance(left, Problem) or isinstance(right, Problem):
                result.append(_invalid((left, right)) or where)
                continue
            try:
                value = float(operation(left, right))
                result.append(value if math.isfinite(value) else overflow)
            except ZeroDivisionError:
                result.append(zero)
        return result
    if op in UNARY:
        unary_operation = UNARY[op]
        for cell in first:
            if isinstance(cell, Problem):
                result.append(cell)
            else:
                value = float(unary_operation(cell))
                result.append(value if math.isfinite(value) else overflow)
        return result
    if op == "REF":
        n = int(node.args[1].value or 0)
        return [warmup] * min(n, width) + list(first[: max(0, width - n)])
    if op in {"EMA", "SMA"}:
        n = float(node.args[1].value or 0)
        m = float(node.args[2].value or 0) if op == "SMA" else 0
        alpha = 2 / (n + 1)
        seeded = False
        for cell in first:
            if not seeded or isinstance(cell, Problem):
                value = cell
                seeded |= isinstance(cell, float)
            else:
                previous = result[-1]
                value = (
                    previous
                    if isinstance(previous, Problem)
                    else ((m * cell + (n - m) * previous) / n if op == "SMA" else alpha * cell + (1 - alpha) * previous)
                )
            result.append(overflow if isinstance(value, float) and not math.isfinite(value) else value)
        return result
    if op == "IF":
        for condition, yes, no in zip(*args, strict=True):
            if isinstance(condition, Problem) or isinstance(yes, Problem) or isinstance(no, Problem):
                missing = next(
                    (v for v in (condition, yes, no) if isinstance(v, Problem) and v.code == "missing_input"), None
                )
                value = missing or (condition if isinstance(condition, Problem) else yes if condition else no)
            else:
                value = yes if condition else no
            result.append(value)
        return result
    seeded = False
    total: Cell = 0.0
    first_valid: int | None = None
    for i in range(width):
        row = [arg[i] for arg in args]
        if op == "CONST":
            value = first[-1]
        elif op == "BARSCOUNT":
            current = row[0]
            previous = result[-1] if result else 0.0
            if isinstance(previous, Problem):
                value = _invalid((previous, current)) or previous
            elif isinstance(current, Problem):
                value = 0.0 if first_valid is None and current.code == "warmup_short" else current
            else:
                if first_valid is None:
                    first_valid = i
                value = float(i - first_valid + 1)
        elif op == "SUM":
            current, period = row
            if not (not seeded and isinstance(current, Problem) and current.code == "warmup_short"):
                seeded = True
                invalid = _invalid((total, current))
                total = invalid if invalid else sum(v for v in (total, current) if isinstance(v, float))
                if isinstance(total, float) and not math.isfinite(total):
                    total = overflow
            if isinstance(period, Problem):
                value = _invalid(row) or period
            elif not period.is_integer() or period < 0:
                value = _invalid(row) or replace(
                    where, code="invalid", message="SUM 周期必须是非负整数", parameter=node.args[1].token.text
                )
            elif period == 0:
                value = total if seeded else warmup
            else:
                n = int(period)
                values = first[i + 1 - n : i + 1] if i + 1 >= n else [*first[: i + 1], warmup]
                value = _invalid(values) or sum(v for v in values if isinstance(v, float))
        elif op == "BETWEEN":
            invalid = _invalid(row)
            if invalid:
                value = invalid
            else:
                current, lower, upper = [v for v in row if isinstance(v, float)]
                value = float(min(lower, upper) <= current <= max(lower, upper))
        else:
            # 解析器只产出已实现的运算，剩余的只有 CROSS。
            values = [*row, first[i - 1], args[1][i - 1]] if i else [warmup]
            invalid = _invalid(values)
            if invalid:
                value = invalid
            else:
                numbers = [v for v in values if isinstance(v, float)]
                a, b, prev_a, prev_b = numbers
                value = float(a > b and prev_a <= prev_b)
        result.append(overflow if isinstance(value, float) and not math.isfinite(value) else value)
    return result


def _validate_inputs(plan: Selection, use: FormulaUse, output: str | None, inputs: FormulaInputs) -> tuple[Bar, ...]:
    root = plan.root
    location = Problem(
        "missing_input",
        "所需输入缺失",
        formula_id=use.formula_id,
        output=output,
        subject=inputs.subject,
        line=root.token.line,
        column=root.token.column,
        function=root.op,
    )
    if plan.deps.current_fields:
        current = inputs.current
        if current is None:
            raise Rejected(location)
        problems = {p.field: p for p in current.problems if p.field in plan.deps.current_fields}
        # 先检查所选输出的来源失败，避免被其他缺字段、历史不足或 IF 分支降级为成员跳过。
        todo = [root] if problems else []
        seen = set()
        while todo:
            node = todo.pop()
            if node in seen:
                continue
            seen.add(node)
            field = CURRENT.get(node.op) or ("last" if POSITION.get(node.op) == "return_pct" else None)
            if field in problems:
                problem = problems[field]
                raise Rejected(
                    replace(
                        location,
                        code=problem.code,
                        message=problem.message,
                        field=field,
                        line=node.token.line,
                        column=node.token.column,
                        function=node.op,
                    )
                )
            todo.extend(reversed(node.args))
    bars = ()
    if plan.deps.minimum_bars:
        history = inputs.history
        if history is None:
            raise Rejected(location)
        bars = history.bars[-use.inputs.window :]
        if len(bars) < plan.deps.minimum_bars:
            code = "history_short" if len(bars) < plan.structural_minimum else "warmup_short"
            raise Rejected(replace(location, code=code, message=f"历史不足 {plan.deps.minimum_bars} 根"))
        if not use.inputs.include_in_progress and any(not bar.complete for bar in bars):
            raise Rejected(replace(location, message="窗口中存在未完成的 K 线"))
    if plan.deps.position_fields and inputs.position is None:
        raise Rejected(location)
    if plan.deps.fact_fields and inputs.facts is None:
        raise Rejected(replace(location, field="facts"))
    if plan.deps.event_days and inputs.limit_events is None:
        raise Rejected(replace(location, field="limit_events"))
    if "return_pct" in plan.deps.position_fields and (inputs.current is None or inputs.current.last is None):
        raise Rejected(replace(location, field="last"))
    return bars


def evaluate(snapshot: FormulaSnapshot, inputs: FormulaInputs) -> dict[str, float]:
    """
    固定输入并共享中间序列，返回全部所选输出的末值；任一不可计算则拒绝整次引用。
    """
    if not snapshot.definition.outputs:
        raise Rejected(
            Problem("invalid", "仅筛选公式没有命名输出", formula_id=snapshot.use.formula_id, subject=inputs.subject)
        )
    result = _evaluate(snapshot, inputs)
    assert isinstance(result, dict)
    return result


def matches(snapshot: FormulaSnapshot, inputs: FormulaInputs) -> bool:
    """
    仅筛选公式直接用末尾条件判断是否通过，不产生因子输出。
    """
    if snapshot.definition.outputs:
        raise Rejected(
            Problem("invalid", "命名输出须配置比较规则", formula_id=snapshot.use.formula_id, subject=inputs.subject)
        )
    result = _evaluate(snapshot, inputs)
    assert isinstance(result, bool)
    return result


def _evaluate(snapshot: FormulaSnapshot, inputs: FormulaInputs) -> dict[str, float] | bool:
    use = snapshot.use
    try:
        plans = select(snapshot.definition, use)
    except Rejected as exc:
        raise Rejected(replace(exc.problem, subject=inputs.subject)) from exc
    bars = ()
    problems = []
    for output, plan in plans.items():
        try:
            selected_bars = _validate_inputs(plan, use, output, inputs)
        except Rejected as exc:
            problems.append(exc.problem)
            continue
        if selected_bars:
            bars = selected_bars
    if problems:
        # 后选输出的公共来源失败不能被先选输出的单股缺数据掩盖。
        member_failures = {"missing_input", "expired", "history_short", "warmup_short"}
        raise Rejected(next((p for p in problems if p.code not in member_failures), problems[0]))
    security = inputs.subject.security if isinstance(inputs.subject, PositionKey) else inputs.subject
    # 先验证完整输入，再裁剪纯有限窗口的计算范围；递推与累计依赖仍保留全部 W 根。
    required = max(plan.deps.minimum_bars for plan in plans.values())
    bars = bars[-required:] if required else ()
    width = len(bars) or 1
    memo: dict[Expr, Sequence[Cell]] = {}
    fields: dict[str, tuple[Sequence[Cell], bool]] = {}

    def series(node: Expr) -> Sequence[Cell]:
        if node in memo:
            return memo[node]
        where = Problem(
            "missing_input",
            "所需输入字段缺失",
            formula_id=use.formula_id,
            output=output,
            subject=inputs.subject,
            line=node.token.line,
            column=node.token.column,
            function=node.op,
        )
        if node.op in HISTORY:
            field = HISTORY[node.op]
            if field not in fields:
                divisor = 100 if field == "volume_shares" else 1
                column: Sequence[Cell] = [
                    float(v) / divisor if (v := getattr(bar, field)) is not None and math.isfinite(v) else where
                    for bar in bars
                ]
                fields[field] = column, any(isinstance(v, Problem) for v in column)
            column, has_missing = fields[field]
            # 正常列直接共享；错误列重新绑定表达式位置，避免别名改变错误行列。
            values: Sequence[Cell] = [where if isinstance(v, Problem) else v for v in column] if has_missing else column
        elif node.op in FACTS:
            field = FACTS[node.op]
            facts = inputs.facts
            if facts is None:
                raise Rejected(replace(where, field=field))
            if field == "listing_date":
                listing = facts.listing_date
                stamp = facts.finance_stamp
                if listing is None or stamp is None or listing > stamp.trading_date:
                    raise Rejected(replace(where, field=field))
                values = _Constant(float((stamp.trading_date - listing).days), width)
            else:
                shares = getattr(facts, field)
                if shares is None or not math.isfinite(shares) or shares <= 0:
                    raise Rejected(replace(where, field=field))
                values = _Constant(float(shares / 100), width)
        elif node.op.partition(":")[0] in TEXT_FUNCTIONS:
            function, _, text = node.op.partition(":")
            if function == "CODELIKE":
                matched = security.code.startswith(text)
            else:
                if function == "INDUSTRYIS":
                    industry = inputs.facts.industry if inputs.facts else None
                    if not industry:
                        raise Rejected(replace(where, field="industry"))
                    matched = industry == text
                else:
                    name = inputs.facts.name if inputs.facts else None
                    if not name:
                        raise Rejected(replace(where, field="name"))
                    matched = text in name if function == "NAMEINCLUDE" else name.startswith(text)
            values = _Constant(float(matched), width)
        elif node.op in CURRENT or node.op in POSITION:
            field = (CURRENT | POSITION)[node.op]
            owner = inputs.current if node.op in CURRENT else inputs.position
            if field == "main_net_inflow" and (
                inputs.current is None
                or inputs.current.flow_stamp is None
                or inputs.current.flow_stamp.trading_date != inputs.current.stamp.trading_date
            ):
                raise Rejected(replace(where, field=field))
            v = getattr(owner, field)
            if v is None or not math.isfinite(v):
                raise Rejected(replace(where, field=field))
            # DYNAINFO(8) 用手，(14) 用比例；合同用股和百分数，持仓收益率仍用百分数。
            value = float(v / 100) if node.op in {"DYNAINFO(8)", "DYNAINFO(14)"} else float(v)
            values = _Constant(value, width)
        elif node.op == "DRAGONBOARD":
            facts = inputs.facts
            if facts is None or facts.dragon_stamp is None:
                raise Rejected(replace(where, field="dragon_dates"))
            end = facts.dragon_stamp.trading_date
            start = end - timedelta(days=int(node.args[0].value or 1))
            found = any(start <= day < end for day in facts.dragon_dates)
            if not found and (facts.dragon_complete_from is None or facts.dragon_complete_from > start):
                raise Rejected(replace(where, field="dragon_dates"))
            values = _Constant(float(found), width)
        elif node.op in EVENT_FUNCTIONS:
            assert inputs.limit_events is not None
            raw_count = node.args[0].value if node.args else 1
            if raw_count is None or not float(raw_count).is_integer() or raw_count < 1:
                raise Rejected(replace(where, code="invalid", field="limit_events"))
            count = int(raw_count)
            window = inputs.limit_events
            days = window.requested_days[-count:]
            if len(days) != count or tuple(sorted(set(days))) != days:
                raise Rejected(replace(where, field="limit_events"))
            records = {
                event.trading_date: event
                for event in inputs.limit_events.events
                if event.security == security and event.trading_date in days
            }
            if node.op in {"LIMITUPCOUNT", "BROKENCOUNT"} and any(
                day not in records and day not in window.complete_days for day in days
            ):
                raise Rejected(replace(where, field="limit_events"))
            statuses = [records[day].status if day in records else None for day in days]
            if node.op == "SEALAMOUNT":
                record = records.get(days[0])
                if record is None or record.status != "sealed" or record.seal_amount is None:
                    raise Rejected(replace(where, field="seal_amount"))
                value = float(record.seal_amount)
            elif node.op == "SEALRATIO":
                if inputs.current is None or inputs.current.stamp.trading_date != days[0]:
                    raise Rejected(replace(where, field="seal_ratio"))
                record = records.get(days[0])
                amount = inputs.current.amount if inputs.current else None
                if (
                    record is None
                    or record.status != "sealed"
                    or record.seal_amount is None
                    or amount is None
                    or amount <= 0
                ):
                    raise Rejected(replace(where, field="seal_ratio"))
                value = float(record.seal_amount / amount)
            elif node.op == "LIMITUPCOUNT":
                value = float(sum(status == "sealed" for status in statuses))
            elif node.op == "BROKENCOUNT":
                value = 0.0
                for event in records.values():
                    if event.broken_count is None or event.broken_count < 0:
                        raise Rejected(replace(where, field="broken_count"))
                    value += event.broken_count
            else:
                streak = 0
                for day in reversed(days):
                    if day not in records and day not in window.complete_days:
                        raise Rejected(replace(where, field="limit_events"))
                    if day not in records or records[day].status != "sealed":
                        break
                    streak += 1
                if streak == count:
                    raise Rejected(replace(where, code="missing_input", field="limit_events"))
                value = float(streak)
            values = _Constant(value, width)
        elif node.value is not None:
            values = _Constant(float(node.value), width)
        else:
            args = [series(arg) for arg in node.args]
            if node.op == "CONST":
                values = _Constant(args[0][-1], width)
            elif node.op in {*BINARY, *UNARY, "IF", "BETWEEN"} and all(isinstance(arg, _Constant) for arg in args):
                values = _Constant(_compute(node, [arg[:1] for arg in args], 1, where)[0], width)
            else:
                values = _compute(node, args, width, where)
        memo[node] = values
        return values

    values: dict[str, float] = {}
    kinds = {o.name: o.kind for o in snapshot.definition.outputs}
    for output, plan in plans.items():
        value = series(plan.root)[-1]
        if isinstance(value, Problem):
            raise Rejected(replace(value, output=output))
        if (output is None or kinds[output] == "signal") and value not in (0, 1):
            root = plan.root
            raise Rejected(
                Problem(
                    "invalid",
                    "信号最终值必须为 0 或 1",
                    formula_id=use.formula_id,
                    output=output,
                    subject=inputs.subject,
                    line=root.token.line,
                    column=root.token.column,
                    function=root.op,
                )
            )
        if output is None:
            return value == 1
        values[output] = value
    return values
