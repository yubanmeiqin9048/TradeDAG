from __future__ import annotations

import math
import operator
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import replace
from decimal import ROUND_HALF_UP, Decimal
from itertools import repeat
from typing import overload
from zoneinfo import ZoneInfo

from tradedag_sdk.data import Bar, Quote
from tradedag_sdk.types import (
    PositionKey,
    Problem,
    Rejected,
    Security,
    is_etf_security,
    price_tick,
    security_type_code,
)

from .language import (
    CURRENT,
    EVENT_FIELDS,
    FACTS,
    HISTORY,
    POSITION,
    STATIC_FIELDS,
    TEXT_FUNCTIONS,
    Expr,
    current_quote_fields,
)
from .models import FormulaInputs, FormulaSnapshot, FormulaUse, KlineInput, Parameter
from .rolling import Cell, expanding_rank, longcross, rolling
from .validation import DEFAULT_KLINE_INPUT, INLINE_FORMULA_ID, Selection, select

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

_ROLLING_OPS = frozenset({"MA", "COUNT", "HHV", "LLV", "STD"})
_RANK_OPS = frozenset({"HOD", "LOD"})
_MEMBER_FAILURE_CODES = frozenset({"missing_input", "expired", "history_short", "warmup_short"})
_HISTORY_VOLUME_FIELD = "volume_shares"
_CROSS_OP = "CROSS"


def _first_invalid_preferring_missing(cells: Sequence[Cell]) -> Problem | None:
    problems = [cell for cell in cells if isinstance(cell, Problem)]
    if not problems:
        return None
    return next((problem for problem in problems if problem.code == "missing_input"), problems[0])


def resolve_etf_quote(
    security: Security, field: str, quote: Quote | None, *, where: Problem | None = None
) -> float | Problem:
    """
    IOPV 与折溢价率均要求同次报价的有效最新价和正值实时参考净值。
    """
    base = where or Problem("missing_input", "")
    if not is_etf_security(security):
        return replace(base, field=field, message="非场内 ETF 不支持 IOPV 与折溢价率")
    if quote is None or quote.last is None or not quote.last.is_finite() or quote.last <= 0:
        return replace(base, field="last", message="缺少当日有效最新价")
    if quote.iopv is None or not quote.iopv.is_finite() or quote.iopv <= 0:
        return replace(base, field="iopv", message="缺少有效的正值实时 IOPV")
    value = float(quote.iopv if field == "iopv" else quote.last / quote.iopv - 1)
    if not math.isfinite(value):
        return replace(base, code="overflow", field=field, message="双精度结果不是有限值")
    return value


def _calculation_bars(bars: tuple[Bar, ...], plans: Mapping[str | None, Selection]) -> tuple[Bar, ...]:
    required = max(plan.deps.minimum_bars for plan in plans.values())
    return bars[-required:] if required else ()


def _history_field_column(field: str, bars: tuple[Bar, ...], where: Problem) -> tuple[list[Cell], bool]:
    divisor = 100 if field == _HISTORY_VOLUME_FIELD else 1
    column: list[Cell] = [
        float(v) / divisor if (v := getattr(bar, field)) is not None and math.isfinite(v) else where for bar in bars
    ]
    return column, any(isinstance(v, Problem) for v in column)


def _select_validation_failure(problems: list[Problem]) -> Problem:
    return next((problem for problem in problems if problem.code not in _MEMBER_FAILURE_CODES), problems[0])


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


def _limit_price(base: float, ratio: float, tick: Decimal, *, up: bool) -> float | None:
    if not (math.isfinite(base) and math.isfinite(ratio)) or base <= 0 or ratio < 0:
        return None
    if not up and ratio >= 1:
        return None
    base_d = Decimal(str(base))
    ratio_d = Decimal(str(ratio))
    raw = base_d * (Decimal(1) + ratio_d) if up else base_d * (Decimal(1) - ratio_d)
    quantized = raw.quantize(tick, rounding=ROUND_HALF_UP)
    if quantized <= 0:
        return None
    value = float(quantized)
    return value if math.isfinite(value) else None


def _compute(node: Expr, args: list[Sequence[Cell]], width: int, where: Problem, *, tick: Decimal) -> list[Cell]:
    op = node.op
    first = args[0]
    if op in _ROLLING_OPS or (op == "SUM" and node.args[1].value is not None and node.args[1].value > 0):
        return rolling(op, first, int(node.args[1].value or 0), where)
    if op in _RANK_OPS:
        period = int(node.args[1].value or 0)
        return rolling(op, first, period, where) if period > 0 else expanding_rank(op, first, where)
    if op == "LONGCROSS":
        return longcross(first, args[1], int(node.args[2].value or 0), where)
    if op == "COALESCE":
        out: list[Cell] = []
        for i in range(width):
            chosen: Cell = where
            for arg in args:
                cell = arg[i]
                if isinstance(cell, Problem):
                    chosen = cell
                    if cell.code == "missing_input":
                        continue
                    break
                chosen = cell
                break
            out.append(chosen)
        return out
    if op == "BARSLASTCOUNT":
        streaks: list[Cell] = []
        previous: Cell = replace(where, code="warmup_short", message="窗口内无法确定连续区间的起点")
        for cell in first:
            if isinstance(cell, Problem):
                previous = cell
            elif not cell:
                previous = 0.0
            elif isinstance(previous, float):
                previous += 1
            streaks.append(previous)
        return streaks
    result: list[Cell] = []
    warmup = replace(where, code="warmup_short", message="尚无完整前置窗口")
    zero = replace(where, code="division_by_zero", message="除数为零")
    overflow = replace(where, code="overflow", message="双精度结果不是有限值")
    if op in {"ZTPRICE", "DTPRICE"}:
        up = op == "ZTPRICE"
        invalid_limit = replace(where, code="invalid", message=f"{op} 基准价须为正数且比例须合法")
        for left, right in zip(first, args[1], strict=True):
            if isinstance(left, Problem) or isinstance(right, Problem):
                result.append(_first_invalid_preferring_missing((left, right)) or where)
                continue
            computed = _limit_price(left, right, tick, up=up)
            result.append(computed if computed is not None else invalid_limit)
        return result
    if op in BINARY:
        operation = BINARY[op]
        for left, right in zip(first, args[1], strict=True):
            if isinstance(left, Problem) or isinstance(right, Problem):
                result.append(_first_invalid_preferring_missing((left, right)) or where)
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
                value = _first_invalid_preferring_missing((previous, current)) or previous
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
                invalid = _first_invalid_preferring_missing((total, current))
                total = invalid if invalid else sum(v for v in (total, current) if isinstance(v, float))
                if isinstance(total, float) and not math.isfinite(total):
                    total = overflow
            if isinstance(period, Problem):
                value = _first_invalid_preferring_missing(row) or period
            elif not period.is_integer() or period < 0:
                value = _first_invalid_preferring_missing(row) or replace(
                    where, code="invalid", message="SUM 周期必须是非负整数", parameter=node.args[1].token.text
                )
            elif period == 0:
                value = total if seeded else warmup
            else:
                n = int(period)
                values = first[i + 1 - n : i + 1] if i + 1 >= n else [*first[: i + 1], warmup]
                value = _first_invalid_preferring_missing(values) or sum(v for v in values if isinstance(v, float))
        elif op == "BETWEEN":
            invalid = _first_invalid_preferring_missing(row)
            if invalid:
                value = invalid
            else:
                current, lower, upper = [v for v in row if isinstance(v, float)]
                value = float(min(lower, upper) <= current <= max(lower, upper))
        elif op == _CROSS_OP:
            values = [*row, first[i - 1], args[1][i - 1]] if i else [warmup]
            invalid = _first_invalid_preferring_missing(values)
            if invalid:
                value = invalid
            else:
                numbers = [v for v in values if isinstance(v, float)]
                a, b, prev_a, prev_b = numbers
                value = float(a > b and prev_a <= prev_b)
        else:
            raise AssertionError(f"unsupported formula op: {op}")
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
    if plan.deps.current_fields and inputs.current is not None:
        current = inputs.current
        problems = {p.field: p for p in current.problems if p.field in plan.deps.current_fields}
        todo = [root] if problems else []
        seen: set[Expr] = set()
        while todo:
            node = todo.pop()
            if node in seen:
                continue
            seen.add(node)
            node_fields = (
                current_quote_fields(node.op)
                if node.op in CURRENT
                else ("last",)
                if POSITION.get(node.op) == "return_pct"
                else ()
            )
            for field in node_fields:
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
    if plan.deps.fact_fields and inputs.facts is not None:
        facts_in = inputs.facts
        fact_problems = {p.field: p for p in facts_in.problems if p.field in plan.deps.fact_fields}
        todo_facts = [root] if fact_problems else []
        seen_facts: set[Expr] = set()
        while todo_facts:
            node = todo_facts.pop()
            if node in seen_facts:
                continue
            seen_facts.add(node)
            fact_field = FACTS.get(node.op)
            if fact_field is None and node.op.startswith(("NAMELIKE:", "NAMEINCLUDE:")):
                fact_field = "name"
            elif fact_field is None and node.op.startswith("INBLOCK:"):
                fact_field = "blocks"
            if fact_field is not None and fact_field in fact_problems:
                problem = fact_problems[fact_field]
                raise Rejected(
                    replace(
                        location,
                        code=problem.code,
                        message=problem.message,
                        field=fact_field,
                        line=node.token.line,
                        column=node.token.column,
                        function=node.op,
                    )
                )
            todo_facts.extend(reversed(node.args))
    bars: tuple[Bar, ...] = ()
    if plan.deps.minimum_bars:
        history = inputs.history
        if history is None:
            raise Rejected(location)
        bars = history.bars[-plan.deps.minimum_bars :]
        if len(bars) < plan.deps.minimum_bars:
            code = "history_short" if len(bars) < plan.structural_minimum else "warmup_short"
            raise Rejected(replace(location, code=code, message=f"历史不足 {plan.deps.minimum_bars} 根"))
        if use.inputs is not None and not use.inputs.include_in_progress and any(not bar.complete for bar in bars):
            raise Rejected(replace(location, message="窗口中存在未完成的 K 线"))
    if plan.deps.event_days and inputs.limit_events is None:
        raise Rejected(replace(location, field="limit_events"))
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
    仅筛选公式或包含末尾未命名条件的公式直接用末尾条件判断是否通过，不产生因子输出。
    """
    if snapshot.use.outputs:
        raise Rejected(
            Problem("invalid", "命名输出须配置比较规则", formula_id=snapshot.use.formula_id, subject=inputs.subject)
        )
    result = _evaluate(snapshot, inputs)
    assert isinstance(result, bool)
    return result


def evaluate_expression(
    selection: Selection,
    spec: KlineInput | None,
    inputs: FormulaInputs,
    *,
    security: Security | None = None,
) -> float:
    """
    对已编译的内联表达式在固定输入上求值并返回单个有限数值（条件表达式返回 1.0 或 0.0）。
    """
    effective = spec or (DEFAULT_KLINE_INPUT if selection.deps.minimum_bars else None)
    use = FormulaUse(INLINE_FORMULA_ID, (), {}, effective, security=security)
    plans: dict[str | None, Selection] = {None: selection}
    bars = _validate_inputs(selection, use, None, inputs)
    value = _run_plans(plans, use, (), inputs, bars)[None]
    assert isinstance(value, float)
    return value


def _evaluate(snapshot: FormulaSnapshot, inputs: FormulaInputs) -> dict[str, float] | bool:
    use = snapshot.use
    try:
        plans = select(snapshot.definition, use)
    except Rejected as exc:
        raise Rejected(replace(exc.problem, subject=inputs.subject)) from exc
    bars: tuple[Bar, ...] = ()
    problems: list[Problem] = []
    for output, plan in plans.items():
        try:
            selected_bars = _validate_inputs(plan, use, output, inputs)
        except Rejected as exc:
            problems.append(exc.problem)
            continue
        if selected_bars:
            bars = selected_bars
    if problems:
        raise Rejected(_select_validation_failure(problems))
    raw_values = _run_plans(plans, use, snapshot.definition.parameters, inputs, bars)
    values: dict[str, float] = {}
    kinds = {o.name: o.kind for o in snapshot.definition.outputs}
    for output, plan in plans.items():
        value = raw_values[output]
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


def _run_plans(
    plans: Mapping[str | None, Selection],
    use: FormulaUse,
    param_defs: tuple[Parameter, ...],
    inputs: FormulaInputs,
    raw_bars: tuple[Bar, ...],
) -> dict[str | None, float]:
    security = use.security or (inputs.subject.security if isinstance(inputs.subject, PositionKey) else inputs.subject)
    bars = _calculation_bars(raw_bars, plans)
    width = len(bars) or 1
    param_specs = {p.name: p for p in param_defs}
    memo: dict[Expr, Sequence[Cell]] = {}
    fields: dict[str, tuple[Sequence[Cell], bool]] = {}
    current_output: str | None = None

    def series(node: Expr) -> Sequence[Cell]:
        if node in memo:
            return memo[node]
        where = Problem(
            "missing_input",
            "所需输入字段缺失",
            formula_id=use.formula_id,
            output=current_output,
            subject=inputs.subject,
            line=node.token.line,
            column=node.token.column,
            function=node.op,
        )
        if node.op.startswith("VAR:"):
            var_name = node.op.removeprefix("VAR:")
            raw_var = inputs.variables.get(var_name)
            if raw_var is None:
                values: Sequence[Cell] = _Constant(replace(where, field=var_name), width)
            elif isinstance(raw_var, Problem):
                values = _Constant(
                    replace(
                        raw_var,
                        formula_id=raw_var.formula_id or use.formula_id,
                        output=raw_var.output or current_output,
                        subject=raw_var.subject or inputs.subject,
                        line=raw_var.line or node.token.line,
                        column=raw_var.column or node.token.column,
                        field=raw_var.field or var_name,
                    ),
                    width,
                )
            elif not math.isfinite(raw_var):
                values = _Constant(replace(where, field=var_name), width)
            else:
                values = _Constant(float(raw_var), width)
        elif node.op.startswith("PARAM:"):
            param_name = node.op.removeprefix("PARAM:")
            raw_param = inputs.parameter_values.get(param_name)
            spec = param_specs.get(param_name)
            if raw_param is None:
                values = _Constant(replace(where, parameter=param_name, field=param_name), width)
            elif isinstance(raw_param, Problem):
                values = _Constant(
                    replace(
                        raw_param,
                        formula_id=raw_param.formula_id or use.formula_id,
                        output=raw_param.output or current_output,
                        subject=raw_param.subject or inputs.subject,
                        parameter=param_name,
                    ),
                    width,
                )
            elif not math.isfinite(raw_param):
                values = _Constant(replace(where, parameter=param_name, field=param_name), width)
            elif spec is not None and (
                not spec.minimum <= raw_param <= spec.maximum
                or (spec.kind == "integer" and not float(raw_param).is_integer())
            ):
                values = _Constant(
                    replace(where, code="invalid", message="动态参数值超出声明范围", parameter=param_name), width
                )
            else:
                values = _Constant(float(raw_param), width)
        elif node.op == "上榜":
            boards = inputs.dragon_boards
            missing_board = replace(where, field="dragon_board")
            board_dates = tuple(board.trading_date for board in boards)
            dates = tuple(bar.start.astimezone(ZoneInfo("Asia/Shanghai")).date() for bar in bars)
            count = max(selected.deps.board_days for selected in plans.values())
            if len(boards) < count or dates[-count:] != board_dates[-count:]:
                raise Rejected(missing_board)
            board_column: list[Cell] = [missing_board] * (len(dates) - count)
            board_column.extend(
                float(security in board.members) if board.members is not None else missing_board
                for board in boards[-count:]
            )
            values = board_column
        elif node.op in EVENT_FIELDS:
            events = inputs.limit_events
            if events is None:
                raise Rejected(replace(where, field=EVENT_FIELDS[node.op]))
            zone = ZoneInfo("Asia/Shanghai")
            dates = tuple(bar.start.astimezone(zone).date() for bar in bars)
            if not dates or events.requested_days[-1:] != dates[-1:]:
                raise Rejected(replace(where, field="limit_events"))
            records = {}
            conflicts = set()
            for event in events.events:
                if event.security != security:
                    continue
                day = event.trading_date
                if day in records and records[day] != event:
                    conflicts.add(day)
                records[day] = event
            event_column: list[Cell] = []
            missing = replace(where, field=EVENT_FIELDS[node.op])
            problems = dict(events.closing_problems) if node.op == "收盘封板" else {}
            for day in dates:
                event = records.get(day)
                if day in conflicts:
                    event_column.append(replace(missing, message="同一证券同一交易日的涨停事件记录冲突"))
                elif day not in events.requested_days or (event is None and day not in events.complete_days):
                    problem = problems.get(day)
                    event_column.append(replace(missing, message=problem.message) if problem else missing)
                elif node.op == "收盘封板":
                    event_column.append(float(event is not None and event.status == "sealed"))
                elif node.op == "开板次数":
                    count_val = 0 if event is None else event.broken_count
                    event_column.append(float(count_val) if count_val is not None and count_val >= 0 else missing)
                else:
                    amount = event.seal_amount if event is not None and event.status == "sealed" else None
                    event_column.append(
                        float(amount) if amount is not None and math.isfinite(amount) and amount >= 0 else missing
                    )
            values = event_column
        elif node.op in HISTORY:
            field = HISTORY[node.op]
            if field not in fields:
                column, has_problems = _history_field_column(field, bars, where)
                fields[field] = column, has_problems
            column, has_problems = fields[field]
            values = [where if isinstance(v, Problem) else v for v in column] if has_problems else column
        elif node.op in FACTS:
            field = FACTS[node.op]
            facts = inputs.facts
            if facts is None:
                values = _Constant(replace(where, field=field), width)
            elif field == "listing_date":
                listing = facts.listing_date
                stamp = facts.finance_stamp
                if listing is None or stamp is None or listing > stamp.trading_date:
                    values = _Constant(replace(where, field=field), width)
                else:
                    values = _Constant(float((stamp.trading_date - listing).days), width)
            elif field in ("upper_limit", "lower_limit"):
                limit_val = getattr(facts, field)
                if limit_val is None or not math.isfinite(limit_val) or limit_val <= 0:
                    values = _Constant(replace(where, field=field), width)
                else:
                    values = _Constant(float(limit_val), width)
            else:
                shares = getattr(facts, field)
                if shares is None or not math.isfinite(shares) or shares <= 0:
                    values = _Constant(replace(where, field=field), width)
                else:
                    values = _Constant(float(shares / 100), width)
        elif node.op.partition(":")[0] in TEXT_FUNCTIONS:
            function, _, text = node.op.partition(":")
            if function == "CODELIKE":
                matched = security.code.startswith(text)
                values = _Constant(float(matched), width)
            elif function == "INBLOCK":
                blocks = inputs.facts.blocks if inputs.facts else None
                if not blocks:
                    values = _Constant(replace(where, field="blocks"), width)
                else:
                    values = _Constant(float(text in blocks), width)
            else:
                name = inputs.facts.security.name if inputs.facts else None
                if not name:
                    values = _Constant(replace(where, field="name"), width)
                else:
                    matched = text in name if function == "NAMEINCLUDE" else name.startswith(text)
                    values = _Constant(float(matched), width)
        elif node.op in STATIC_FIELDS:
            values = _Constant(float(security_type_code(security)), width)
        elif node.op in ("DYNAINFO(54)", "折溢价率"):
            values = _Constant(resolve_etf_quote(security, CURRENT[node.op], inputs.current, where=where), width)
        elif node.op in CURRENT or node.op in POSITION:
            field = (CURRENT | POSITION)[node.op]
            owner = inputs.current if node.op in CURRENT else inputs.position
            if owner is None:
                values = _Constant(replace(where, field=field), width)
            elif field == "return_pct" and (inputs.current is None or inputs.current.last is None):
                values = _Constant(replace(where, field="last"), width)
            elif field == "main_net_inflow" and (
                inputs.current is None
                or inputs.current.flow_stamp is None
                or inputs.current.flow_stamp.trading_date != inputs.current.stamp.trading_date
            ):
                values = _Constant(replace(where, field=field), width)
            else:
                v = getattr(owner, field)
                if v is None or not math.isfinite(v):
                    values = _Constant(replace(where, field=field), width)
                else:
                    value = float(v / 100) if node.op == "DYNAINFO(8)" else float(v)
                    values = _Constant(value, width)
        elif node.value is not None:
            values = _Constant(float(node.value), width)
        else:
            args = [series(arg) for arg in node.args]
            if node.op == "CONST":
                values = _Constant(args[0][-1], width)
            elif node.op in {*BINARY, *UNARY, "IF", "BETWEEN", "COALESCE", "ZTPRICE", "DTPRICE"} and all(
                isinstance(arg, _Constant) for arg in args
            ):
                values = _Constant(
                    _compute(node, [arg[:1] for arg in args], 1, where, tick=price_tick(security))[0], width
                )
            else:
                values = _compute(node, args, width, where, tick=price_tick(security))
        memo[node] = values
        return values

    results: dict[str | None, float] = {}
    for output, plan in plans.items():
        current_output = output
        value = series(plan.root)[-1]
        if isinstance(value, Problem):
            raise Rejected(replace(value, output=output))
        results[output] = value
    return results
