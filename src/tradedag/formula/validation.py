from __future__ import annotations

import math
import re
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, replace
from functools import lru_cache

from tradedag_sdk.types import Problem, Rejected

from .language import (
    CURRENT,
    EVENT_FIELDS,
    FACTS,
    HISTORY,
    IDENT,
    POSITION,
    RESERVED,
    SERIES_FUNCTIONS,
    STATIC_FIELDS,
    TEXT_FUNCTIONS,
    WINDOWS,
    Expr,
    _Parser,
    current_quote_fields,
)
from .models import (
    ConstantValue,
    Definition,
    Dependencies,
    FormulaInputMode,
    FormulaInputRequirement,
    FormulaUse,
    KlineInput,
    ValueSpec,
)

INLINE_FORMULA_ID = "__inline_expression__"
DEFAULT_KLINE_INPUT = KlineInput("day", "none", False, None)
DEFAULT_RECURSIVE_WINDOW = 120


def _compile_parameter_map(parameters: Mapping[str, ValueSpec]) -> tuple[tuple[str, float | None], ...]:
    items: list[tuple[str, float | None]] = []
    for name, raw in sorted(parameters.items()):
        if isinstance(raw, ConstantValue):
            items.append((name, float("nan") if isinstance(raw.value, bool) else float(raw.value)))
        else:
            items.append((name, None))
    return tuple(items)


@dataclass(frozen=True)
class Selection:
    """
    单个输出的根节点和输入计划；递推、累计及有效周期计数必须交付指定的全部 W 根。
    """

    root: Expr
    deps: Dependencies
    structural_minimum: int


def _compile(
    definition: Definition,
    parameters: Mapping[str, float | None],
    *,
    external_variables: AbstractSet[str] = frozenset(),
) -> tuple[dict[str | None, Expr], dict[Expr, tuple[str, int, bool]]]:
    problem = Problem("invalid", "公式、参数或输出声明不合法", formula_id=definition.formula_id, line=1, column=1)
    if not definition.formula_id.strip() or not definition.name.strip():
        raise Rejected(problem)
    names: set[str] = set()
    for item in (*definition.parameters, *definition.outputs):
        name = item.name.upper()
        if not re.fullmatch(IDENT, name) or name in names or name in RESERVED:
            raise Rejected(replace(problem, parameter=item.name))
        names.add(name)
    if set(parameters) != {p.name for p in definition.parameters}:
        raise Rejected(
            replace(
                problem,
                message="必须显式提供全部声明参数且不能包含额外参数",
                field="parameters",
                line=None,
                column=None,
            )
        )
    for p in definition.parameters:
        actual = parameters[p.name]
        bounds = (p.minimum, p.default, p.maximum)
        if not all(math.isfinite(v) for v in bounds) or not p.minimum <= p.default <= p.maximum:
            raise Rejected(replace(problem, parameter=p.name))
        if p.kind == "integer" and not all(float(v).is_integer() for v in bounds):
            raise Rejected(replace(problem, parameter=p.name))
        if actual is not None and (
            not math.isfinite(actual)
            or not p.minimum <= actual <= p.maximum
            or (p.kind == "integer" and not float(actual).is_integer())
        ):
            raise Rejected(replace(problem, parameter=p.name))
    parser = _Parser(definition, parameters, external_variables=external_variables)
    info: dict[Expr, tuple[str, int, bool]] = {}

    def infer(node: Expr) -> tuple[str, int, bool]:
        if node in info:
            return info[node]
        children = [infer(arg) for arg in node.args]
        shapes = {shape for shape, _, _ in children}
        bars = max((n for _, n, _ in children), default=0)
        recursive = (
            node.op in {"EMA", "SMA", "BARSCOUNT", "BARSLASTCOUNT"}
            or node.op == "SUM"
            and node.args[1].value in {None, 0}
            or node.op in {"HOD", "LOD"}
            and node.args[1].value == 0
            or any(r for _, _, r in children)
        )
        where = replace(problem, line=node.token.line, column=node.token.column, function=node.op, output=parser.output)
        if node.op in HISTORY or node.op in EVENT_FIELDS:
            shape, bars = "series", 1
        elif node.op in {"FINANCE(42)", "涨停价", "跌停价"}:
            shape = "snapshot"
        elif node.op in FACTS or node.op in STATIC_FIELDS or node.op.partition(":")[0] in TEXT_FUNCTIONS:
            shape = "constant"
        elif node.op in CURRENT or node.op in POSITION or node.op.startswith(("PARAM:", "VAR:")):
            shape = "snapshot"
        elif node.op == "CONST":
            if "snapshot" in shapes:
                raise Rejected(replace(where, message="当前标量不可广播为历史序列"))
            shape = "constant"
        elif node.op in SERIES_FUNCTIONS:
            if "snapshot" in shapes:
                raise Rejected(replace(where, message="当前标量不可广播为历史序列"))
            shape = "series"
            bars = 1 if node.op == "BARSCOUNT" else max(1, bars)
            if node.op == "CROSS":
                bars += 1
            if node.op == "LONGCROSS":
                n = node.args[2].value
                if n is None or not float(n).is_integer() or n < 1:
                    raise Rejected(
                        replace(
                            where, message="周期必须是正的固定整数或本次标量参数", parameter=node.args[2].token.text
                        )
                    )
                bars += int(n)
            if node.op in WINDOWS and not (node.op == "SUM" and node.args[1].value is None):
                n = node.args[1].value
                if n is None or not float(n).is_integer() or n < (0 if node.op in {"REF", "SUM", "HOD", "LOD"} else 1):
                    raise Rejected(
                        replace(
                            where, message="周期必须是合法的固定整数或本次标量参数", parameter=node.args[1].token.text
                        )
                    )
                if node.op == "STD" and n < 2:
                    raise Rejected(replace(where, message="STD 估算标准差至少需要 2 个样本"))
                if node.op == "SMA":
                    m = node.args[2].value
                    if m is None or not float(m).is_integer() or not 1 <= m <= n:
                        raise Rejected(
                            replace(where, message="SMA 权重必须是 1 至周期内的整数", parameter=node.args[2].token.text)
                        )
                if node.op not in {"EMA", "SMA"} and not (node.op in {"SUM", "HOD", "LOD"} and n == 0):
                    bars += int(n) - (0 if node.op == "REF" else 1)
        else:
            shape = "snapshot" if "snapshot" in shapes else "series" if "series" in shapes else "constant"
        info[node] = shape, bars, recursive
        return info[node]

    try:
        outputs = parser.parse()
        for parser.output, node in outputs.items():
            infer(node)
        parser.output = None
        for node in parser.names.values():
            infer(node)
    except RecursionError as exc:
        raise Rejected(replace(problem, message="公式嵌套过深")) from exc
    return outputs, info


def _requirement_for_root(root: Expr, info: dict[Expr, tuple[str, int, bool]]) -> FormulaInputRequirement:
    ops: set[str] = set()
    seen: set[Expr] = set()
    todo = [root]
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            ops.add(node.op)
            todo.extend(node.args)
    uses_history = any(op in HISTORY or op in SERIES_FUNCTIONS for op in ops)
    event_fields = {EVENT_FIELDS[op] for op in ops if op in EVENT_FIELDS}
    uses_event_fields = bool(event_fields)
    uses_dragon_board = "dragon_board" in event_fields
    uses_position_fields = any(op in POSITION for op in ops)
    mode: FormulaInputMode = "closed_day" if uses_event_fields else "kline" if uses_history else "none"
    _, bars, recursive = info[root]
    return FormulaInputRequirement(
        mode=mode,
        uses_history=uses_history,
        uses_event_fields=uses_event_fields,
        uses_dragon_board=uses_dragon_board,
        uses_position_fields=uses_position_fields,
        uses_recursive_window=recursive,
        minimum_bars=bars,
    )


def enrich_definition(definition: Definition) -> Definition:
    """
    校验全部语句并按 AST 为公式定义及各命名输出填充后端权威行情输入需求。
    """
    outputs, info = _compile(definition, {p.name: p.default for p in definition.parameters})
    per_output = {name: _requirement_for_root(root, info) for name, root in outputs.items() if name is not None}
    all_reqs = [_requirement_for_root(root, info) for root in outputs.values()]
    uses_history = any(r.uses_history for r in all_reqs)
    uses_event_fields = any(r.uses_event_fields for r in all_reqs)
    uses_dragon_board = any(r.uses_dragon_board for r in all_reqs)
    uses_position_fields = any(r.uses_position_fields for r in all_reqs)
    uses_recursive_window = any(r.uses_recursive_window for r in all_reqs)
    mode: FormulaInputMode = "closed_day" if uses_event_fields else "kline" if uses_history else "none"
    overall = FormulaInputRequirement(
        mode=mode,
        uses_history=uses_history,
        uses_event_fields=uses_event_fields,
        uses_dragon_board=uses_dragon_board,
        uses_position_fields=uses_position_fields,
        uses_recursive_window=uses_recursive_window,
        minimum_bars=max((r.minimum_bars for r in all_reqs), default=0),
    )
    enriched_outputs = tuple(
        replace(out, input_requirement=per_output.get(out.name, FormulaInputRequirement()))
        for out in definition.outputs
    )
    return replace(definition, outputs=enriched_outputs, input_requirement=overall)


def validate_definition(definition: Definition) -> FormulaInputRequirement:
    """
    用默认参数校验全部语句（含未被输出引用的中间变量），并返回整份公式的行情输入需求。
    """
    return enrich_definition(definition).input_requirement


def select(definition: Definition, use: FormulaUse) -> dict[str | None, Selection]:
    """
    按完整定义和引用复用有界编译计划；None 为仅筛选公式或带末尾未命名信号的末尾条件。
    """
    parameters = _compile_parameter_map(use.parameters)
    return dict(_selected(definition, use.formula_id, use.outputs, parameters, use.inputs))


def inspect_expression(
    text: str,
    *,
    external_variables: AbstractSet[str] = frozenset(),
) -> FormulaInputRequirement:
    """
    按与公式库一致的通达信子集校验内联表达式并返回其 AST 推导的行情输入需求。
    """
    if not text.strip():
        raise Rejected(Problem("invalid", "表达式不能为空", line=1, column=1))
    definition = Definition(INLINE_FORMULA_ID, "内联表达式", text, (), ())
    outputs, info = _compile(definition, {}, external_variables=external_variables)
    return _requirement_for_root(outputs[None], info)


def _validate_kline_inputs(
    formula_id: str,
    roots: tuple[tuple[str | None, Expr], ...],
    info: dict[Expr, tuple[str, int, bool]],
    inputs: KlineInput | None,
    *,
    allow_default_for_fixed: bool,
) -> KlineInput | None:
    selected_infos = [(name, root, *info[root]) for name, root in roots]
    any_history = any(bars > 0 or recursive for _, _, _, bars, recursive in selected_infos)
    any_recursive = any(recursive for _, _, _, _, recursive in selected_infos)
    if not any_history:
        if inputs is not None:
            raise Rejected(
                Problem(
                    "invalid",
                    "当前计算不依赖历史 K 线或逐日事件，无需配置 K 线输入",
                    formula_id=formula_id,
                    field="inputs",
                )
            )
        return None
    effective = (
        inputs
        if inputs is not None
        else (DEFAULT_KLINE_INPUT if (allow_default_for_fixed and not any_recursive) else None)
    )
    if effective is None:
        if any_recursive:
            raise Rejected(
                Problem(
                    "invalid",
                    "包含递推或无界回看计算，必须设置预热/回看窗口根数",
                    formula_id=formula_id,
                    parameter="window",
                )
            )
        raise Rejected(
            Problem(
                "invalid",
                "当前公式输出依赖历史 K 线或逐日事件，须配置 K 线输入口径",
                formula_id=formula_id,
                field="inputs",
            )
        )
    if not any_recursive:
        if effective.window is not None:
            raise Rejected(
                Problem(
                    "invalid",
                    "固定窗口计算由参数自动确定所需根数，不能设置窗口根数",
                    formula_id=formula_id,
                    parameter="window",
                )
            )
        return effective
    if effective.window is None:
        raise Rejected(
            Problem(
                "invalid",
                "包含递推或无界回看计算，必须设置预热/回看窗口根数",
                formula_id=formula_id,
                parameter="window",
            )
        )
    if effective.window < 1:
        raise Rejected(
            Problem(
                "invalid",
                "预热/回看窗口至少需要 1 根",
                formula_id=formula_id,
                parameter="window",
            )
        )
    for name, root, _, bars, _ in selected_infos:
        if effective.window < bars:
            raise Rejected(
                Problem(
                    "invalid",
                    f"预热/回看窗口至少需要 {bars} 根",
                    formula_id=formula_id,
                    output=name,
                    parameter="window",
                    function=root.op,
                    line=root.token.line,
                    column=root.token.column,
                )
            )
    return effective


def compile_expression(
    text: str,
    spec: KlineInput | None = None,
    *,
    external_variables: AbstractSet[str] = frozenset(),
) -> Selection:
    """
    按与公式库一致的通达信子集校验并编译内联表达式，返回其执行计划与依赖闭包。
    """
    if not text.strip():
        raise Rejected(Problem("invalid", "表达式不能为空", line=1, column=1))
    return _compiled_expression(text, spec, frozenset(external_variables))


@lru_cache(maxsize=256)
def _compiled_expression(
    text: str,
    spec: KlineInput | None,
    external_variables: frozenset[str],
) -> Selection:
    definition = Definition(INLINE_FORMULA_ID, "内联表达式", text, (), ())
    outputs, info = _compile(definition, {}, external_variables=external_variables)
    effective = _validate_kline_inputs(
        INLINE_FORMULA_ID,
        ((None, outputs[None]),),
        info,
        spec,
        allow_default_for_fixed=True,
    )
    use = FormulaUse(INLINE_FORMULA_ID, (), {}, effective)
    return _select(definition, use, None, outputs, info, effective)


@lru_cache(maxsize=256)
def _selected(
    definition: Definition,
    formula_id: str,
    names: tuple[str, ...],
    parameters: tuple[tuple[str, float | None], ...],
    inputs: KlineInput | None,
) -> tuple[tuple[str | None, Selection], ...]:
    param_map = dict(parameters)
    outputs, info = _compile(definition, param_map)
    if formula_id != definition.formula_id:
        raise Rejected(Problem("invalid", "公式身份不匹配", formula_id=definition.formula_id))
    if len(set(names)) != len(names):
        raise Rejected(Problem("invalid", "须选择至少一个且不重复的输出", formula_id=formula_id, field="outputs"))
    if definition.outputs and not names and None not in outputs:
        raise Rejected(Problem("invalid", "须选择至少一个且不重复的输出", formula_id=formula_id, field="outputs"))
    if not definition.outputs and names:
        raise Rejected(Problem("invalid", "仅筛选公式不能选择输出", formula_id=formula_id, field="outputs"))
    target_names: tuple[str | None, ...] = names or (None,)
    roots: list[tuple[str | None, Expr]] = []
    for name in target_names:
        if name not in outputs:
            message = f"缺少输出 {name}" if name is not None else "缺少末尾未命名筛选表达式"
            raise Rejected(Problem("invalid", message, formula_id=definition.formula_id, output=name))
        roots.append((name, outputs[name]))
    effective = _validate_kline_inputs(
        formula_id,
        tuple(roots),
        info,
        inputs,
        allow_default_for_fixed=False,
    )
    use = FormulaUse(formula_id, names, {}, effective)
    return tuple((name, _select(definition, use, name, outputs, info, effective)) for name in target_names)


def dependencies(plans: dict[str | None, Selection]) -> Dependencies:
    """
    合并已选择输出的字段闭包和最低历史根数，供调用方一次固定输入。
    """
    deps = [p.deps for p in plans.values()]
    return Dependencies(
        tuple(sorted({f for d in deps for f in d.history_fields})),
        tuple(sorted({f for d in deps for f in d.current_fields})),
        tuple(sorted({f for d in deps for f in d.position_fields})),
        max(d.minimum_bars for d in deps),
        tuple(sorted({f for d in deps for f in d.fact_fields})),
        event_days=max(d.event_days for d in deps),
        board_days=max(d.board_days for d in deps),
        needs_sealed=any(d.needs_sealed for d in deps),
        constant_only=all(d.constant_only for d in deps),
        constant_outputs=tuple(
            sorted(name for name, plan in plans.items() if name is not None and plan.deps.constant_only)
        ),
        signal_outputs=tuple(sorted({name for d in deps for name in d.signal_outputs})),
        variable_fields=tuple(sorted({f for d in deps for f in d.variable_fields})),
        dynamic_parameters=tuple(sorted({f for d in deps for f in d.dynamic_parameters})),
    )


def _select(
    definition: Definition,
    use: FormulaUse,
    name: str | None,
    outputs: dict[str | None, Expr],
    info: dict[Expr, tuple[str, int, bool]],
    spec: KlineInput | None,
) -> Selection:
    where = Problem(
        "invalid",
        "公式身份、输出或输入规范不匹配",
        formula_id=definition.formula_id,
        output=name,
    )
    if use.formula_id != definition.formula_id:
        raise Rejected(replace(where, message="公式身份不匹配"))
    if name not in outputs:
        message = f"缺少输出 {name}" if name is not None else "缺少末尾未命名筛选表达式"
        raise Rejected(replace(where, message=message))
    root = outputs[name]
    _, bars, recursive = info[root]
    ops: set[str] = set()
    seen: set[Expr] = set()
    todo = [root]
    while todo:
        node = todo.pop()
        if node not in seen:
            seen.add(node)
            ops.add(node.op)
            todo.extend(node.args)
    hist = {HISTORY[op] for op in ops if op in HISTORY}
    cur = {field for op in ops if op in CURRENT for field in current_quote_fields(op)}
    pos = {POSITION[op] for op in ops if op in POSITION}
    facts = {FACTS[op] for op in ops if op in FACTS}
    event_fields = {EVENT_FIELDS[op] for op in ops if op in EVENT_FIELDS}
    if event_fields and (spec is None or spec.period != "day" or spec.include_in_progress):
        raise Rejected(replace(where, message="逐日事件字段仅支持已收盘日线输入", field="inputs"))
    if any(op.startswith(("NAMELIKE:", "NAMEINCLUDE:")) for op in ops):
        facts.add("name")
    if any(op.startswith("INBLOCK:") for op in ops):
        facts.add("blocks")
    if "return_pct" in pos:
        cur.add("last")
    min_bars = spec.window if (recursive and spec is not None and spec.window is not None) else bars
    board_days = min_bars if "dragon_board" in event_fields else 0
    if board_days > 60:
        raise Rejected(replace(where, message="龙虎榜最多回看 60 个交易日", field="inputs"))
    event_days = min_bars if event_fields - {"dragon_board"} else 0
    variable_fields = tuple(sorted(op.removeprefix("VAR:") for op in ops if op.startswith("VAR:")))
    dynamic_parameters = tuple(sorted(op.removeprefix("PARAM:") for op in ops if op.startswith("PARAM:")))
    has_member_data = (
        bool(
            hist
            or cur
            or pos
            or facts
            or event_days
            or variable_fields
            or dynamic_parameters
            or ops & {"BARSCOUNT", "BARSLASTCOUNT"}
        )
        or any(op in STATIC_FIELDS for op in ops)
        or any(op.startswith("CODELIKE:") for op in ops)
    )
    is_constant = not (has_member_data or board_days)
    is_signal = name is not None and any(o.name == name and o.kind == "signal" for o in definition.outputs)
    deps = Dependencies(
        tuple(sorted(hist)),
        tuple(sorted(cur)),
        tuple(sorted(pos)),
        min_bars,
        tuple(sorted(facts)),
        event_days=event_days,
        board_days=board_days,
        needs_sealed="sealed" in event_fields,
        constant_only=is_constant,
        constant_outputs=(name,) if (is_constant and name is not None) else (),
        signal_outputs=(name,) if (is_signal and name is not None) else (),
        variable_fields=variable_fields,
        dynamic_parameters=dynamic_parameters,
    )
    return Selection(root, deps, bars)


def validate_parameters(definition: Definition, parameters: dict[str, float]) -> None:
    """
    核对复制式预设参数，包括代入后的周期和 SMA 权重约束。
    """
    _compile(definition, parameters)
