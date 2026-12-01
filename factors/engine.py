"""
按选定输出求值，输入已由调用方固定；此模块不读取数据库、不采集行情。
"""

import math
import operator
from collections.abc import Callable, Sequence
from dataclasses import replace
from statistics import stdev

from contracts.common import PositionKey, Problem, Rejected
from contracts.data import Bar
from contracts.formulas import FormulaInputs, FormulaSnapshot, FormulaUse

from .language import CURRENT, FACTS, HISTORY, POSITION, TEXT_FUNCTIONS, Expr
from .validation import Selection, select

type Cell = float | Problem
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
    result: list[Cell] = []
    warmup = replace(where, code="warmup_short", message="尚无完整前置窗口")
    zero = replace(where, code="division_by_zero", message="除数为零")
    overflow = replace(where, code="overflow", message="双精度结果不是有限值")
    seeded = False
    total: Cell = 0.0
    first_valid: int | None = None
    for i in range(width):
        row = [arg[i] for arg in args]
        if op == "IF":
            cond, yes, no = row
            value = next(
                (v for v in row if isinstance(v, Problem) and v.code == "missing_input"),
                cond if isinstance(cond, Problem) else yes if cond else no,
            )
        elif op == "CONST":
            value = first[-1]
        elif op == "REF":
            n = int(node.args[1].value or 0)
            value = first[i - n] if i >= n else warmup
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
        elif op == "LONGCROSS":
            n = int(node.args[2].value or 0)
            values = [*first[i - n : i + 1], *args[1][i - n : i + 1]] if i >= n else [warmup]
            invalid = _invalid(values)
            if invalid:
                value = invalid
            else:
                numbers = [v for v in values if isinstance(v, float)]
                left, right = numbers[: n + 1], numbers[n + 1 :]
                value = float(
                    left[-1] > right[-1]
                    and all(
                        left_value < right_value for left_value, right_value in zip(left[:-1], right[:-1], strict=True)
                    )
                )
        elif op == "BETWEEN":
            invalid = _invalid(row)
            if invalid:
                value = invalid
            else:
                current, lower, upper = [v for v in row if isinstance(v, float)]
                value = float(min(lower, upper) <= current <= max(lower, upper))
        elif op in {"MA", "COUNT", "HHV", "LLV", "CROSS", "STD"}:
            if op == "CROSS":
                values = [*row, first[i - 1], args[1][i - 1]] if i else [warmup]
            else:
                n = int(node.args[1].value or 0)
                values = first[i + 1 - n : i + 1] if i + 1 >= n else [*first[: i + 1], warmup]
            invalid = _invalid(values)
            if invalid:
                value = invalid
            else:
                numbers = [v for v in values if isinstance(v, float)]
                if op == "CROSS":
                    a, b, prev_a, prev_b = numbers
                    value = float(a > b and prev_a <= prev_b)
                elif op == "MA":
                    value = sum(numbers) / len(numbers)
                elif op == "COUNT":
                    value = float(sum(bool(v) for v in numbers))
                elif op == "HHV":
                    value = max(numbers)
                elif op == "STD":
                    value = stdev(numbers)
                else:
                    value = min(numbers)
        elif op in {"EMA", "SMA"}:
            x = row[0]
            if not seeded or isinstance(x, Problem):
                value = x
                seeded |= isinstance(x, float)
            else:
                prev = result[-1]
                n = float(node.args[1].value or 0)
                m = float(node.args[2].value or 0) if op == "SMA" else 0
                value = (
                    prev
                    if isinstance(prev, Problem)
                    else ((m * x + (n - m) * prev) / n if op == "SMA" else (2 / (n + 1)) * x + (1 - 2 / (n + 1)) * prev)
                )
        else:
            invalid = _invalid(row)
            if invalid:
                value = invalid
            else:
                numbers = [v for v in row if isinstance(v, float)]
                try:
                    value = float(UNARY[op](numbers[0])) if op in UNARY else float(BINARY[op](numbers[0], numbers[1]))
                except ZeroDivisionError:
                    value = zero
        result.append(overflow if isinstance(value, float) and not math.isfinite(value) else value)
    return result


def _validate_inputs(plan: Selection, use: FormulaUse, output: str, inputs: FormulaInputs) -> tuple[Bar, ...]:
    root = plan.root
    security = inputs.subject.security if isinstance(inputs.subject, PositionKey) else inputs.subject
    location = Problem(
        "missing_input",
        "所需输入缺失或与对象不匹配",
        formula_id=use.formula_id,
        output=output,
        subject=inputs.subject,
        line=root.token.line,
        column=root.token.column,
        function=root.op,
    )
    if plan.deps.current_fields:
        current = inputs.current
        if current is None or current.security != security:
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
        if history is None or history.security != security or history.spec != use.inputs:
            raise Rejected(location)
        bars = history.bars[-use.inputs.window :]
        if len(bars) < plan.deps.minimum_bars:
            code = "history_short" if len(bars) < plan.structural_minimum else "warmup_short"
            raise Rejected(replace(location, code=code, message=f"历史不足 {plan.deps.minimum_bars} 根"))
        if not use.inputs.include_in_progress and any(not bar.complete for bar in bars):
            raise Rejected(replace(location, message="窗口中存在未完成的 K 线"))
    if plan.deps.position_fields and (inputs.position is None or inputs.position.position != inputs.subject):
        raise Rejected(location)
    if plan.deps.fact_fields and (inputs.facts is None or inputs.facts.security != security):
        raise Rejected(replace(location, field="facts"))
    if "return_pct" in plan.deps.position_fields and (inputs.current is None or inputs.current.last is None):
        raise Rejected(replace(location, field="last"))
    return bars


def evaluate(snapshot: FormulaSnapshot, inputs: FormulaInputs) -> dict[str, float]:
    """
    一次编译、固定输入并共享中间序列，返回全部所选输出的末值；任一不可计算则拒绝整次引用。
    """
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
    width = len(bars) or 1
    memo: dict[Expr, Sequence[Cell]] = {}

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
            values: list[Cell] = []
            for bar in bars:
                v = getattr(bar, HISTORY[node.op])
                values.append(
                    float(v) / (100 if HISTORY[node.op] == "volume_shares" else 1)
                    if v is not None and math.isfinite(v)
                    else where
                )
        elif node.op in FACTS:
            field = FACTS[node.op]
            facts = inputs.facts
            if facts is None:
                raise Rejected(replace(where, field=field))
            v = getattr(facts, field)
            if v is None or not math.isfinite(v) or v <= 0:
                raise Rejected(replace(where, field=field))
            # CAPITAL/TOTALCAPITAL 与 VOL 均以手为单位，行情合同中的股本以股为单位。
            values = [float(v / 100) for _ in range(width)]
        elif node.op.partition(":")[0] in TEXT_FUNCTIONS:
            function, _, text = node.op.partition(":")
            if function == "CODELIKE":
                matched = security.code.startswith(text)
            else:
                name = inputs.facts.name if inputs.facts else None
                if not name:
                    raise Rejected(replace(where, field="name"))
                matched = text in name if function == "NAMEINCLUDE" else name.startswith(text)
            values = [float(matched) for _ in range(width)]
        elif node.op in CURRENT or node.op in POSITION:
            field = (CURRENT | POSITION)[node.op]
            v = getattr(inputs.current if node.op in CURRENT else inputs.position, field)
            if v is None or not math.isfinite(v):
                raise Rejected(replace(where, field=field))
            # DYNAINFO(8) 用手，(14) 用比例；合同用股和百分数，持仓收益率仍用百分数。
            value = float(v / 100) if node.op in {"DYNAINFO(8)", "DYNAINFO(14)"} else float(v)
            values = [value for _ in range(width)]
        elif node.value is not None:
            values = [float(node.value) for _ in range(width)]
        else:
            values = _compute(node, [series(arg) for arg in node.args], width, where)
        memo[node] = values
        return values

    values = {}
    kinds = {o.name: o.kind for o in snapshot.definition.outputs}
    for output, plan in plans.items():
        value = series(plan.root)[-1]
        if isinstance(value, Problem):
            raise Rejected(replace(value, output=output))
        if kinds[output] == "signal" and value not in (0, 1):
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
        values[output] = value
    return values
