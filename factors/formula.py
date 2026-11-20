"""
公式文本的最小词法、语法和双精度常量求值；不执行 Python 或外部调用。
"""

import math
import operator
import re
from dataclasses import dataclass
from typing import NoReturn

from contracts.formulas import (
    FormulaDefinition,
    FormulaDiagnostic,
    FormulaError,
    FormulaParameter,
    FormulaResult,
    FormulaTrial,
    Scalar,
)

_FUNCTIONS = {"REF", "MA", "EMA", "SMA", "HHV", "LLV", "SUM", "COUNT", "CROSS", "IF", "ABS", "MIN", "MAX", "LAST_VALUE"}
_INPUTS = {"O", "H", "L", "C", "V", "OPEN", "HIGH", "LOW", "CLOSE", "VOL", "AMOUNT"}
_RESERVED = _FUNCTIONS | _INPUTS | {"AND", "OR", "NOT"}


@dataclass(frozen=True)
class _Token:
    text: str
    line: int
    column: int


@dataclass(frozen=True)
class _Expression:
    token: _Token
    children: tuple["_Expression", ...] = ()


def _fail(token: _Token, code: str, message: str, field: str | None = None) -> NoReturn:
    raise FormulaError(FormulaDiagnostic(code=code, message=message, line=token.line, column=token.column, field=field))


def _tokens(source: str) -> list[_Token]:
    pattern = re.compile(
        r"\s+|\{[^{}]*\}|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|[^\W\d]\w*|:=|>=|<=|<>|[+*/():;,=<>\-]", re.UNICODE
    )
    tokens: list[_Token] = []
    offset, line, column = 0, 1, 1
    while offset < len(source):
        match = pattern.match(source, offset)
        if match is None:
            _fail(_Token(source[offset], line, column), "syntax", "不支持的字符或未闭合的花括号注释。")
        text = match.group()
        if not text.isspace() and not text.startswith("{"):
            tokens.append(_Token(text, line, column))
        if "\n" in text:
            line += text.count("\n")
            column = len(text.rsplit("\n", 1)[1]) + 1
        else:
            column += len(text)
        offset = match.end()
    return [*tokens, _Token("", line, column)]


class _Parser:
    def __init__(self, source: str) -> None:
        self.tokens = _tokens(source)
        self.index = 0
        self.depth = 0

    @property
    def current(self) -> _Token:
        return self.tokens[self.index]

    def take(self) -> _Token:
        token = self.current
        self.index += 1
        return token

    def expect(self, text: str) -> None:
        if self.current.text != text:
            _fail(self.current, "syntax", f"此处需要 {text}。")
        self.take()

    def expression(self, minimum: int = 0) -> _Expression:
        self.depth += 1
        if self.depth > 128:
            _fail(self.current, "complexity", "表达式嵌套过深，请拆分中间变量。")
        token = self.take()
        if token.text.upper() in {"+", "-", "NOT"}:
            left = _Expression(token, (self.expression(60),))
        elif token.text == "(":
            left = self.expression()
            self.expect(")")
        elif token.text and (token.text[0].isdigit() or token.text.startswith(".") or token.text.isidentifier()):
            if token.text.isidentifier() and self.current.text == "(":
                _fail(token, "unsupported_function", f"当前常量试算尚不支持函数 {token.text}。")
            left = _Expression(token)
        else:
            _fail(token, "syntax", "此处需要数值、变量或括号表达式。")
        priorities = {
            "OR": 10,
            "AND": 20,
            "=": 30,
            "<>": 30,
            "<": 30,
            ">": 30,
            "<=": 30,
            ">=": 30,
            "+": 40,
            "-": 40,
            "*": 50,
            "/": 50,
        }
        while self.current.text.upper() in priorities and priorities[self.current.text.upper()] >= minimum:
            operator = self.take()
            right = self.expression(priorities[operator.text.upper()] + 1)
            left = _Expression(operator, (left, right))
        self.depth -= 1
        return left


@dataclass(frozen=True)
class CompiledFormula:
    """
    完整解析后的当前定义；内部语法树不作为持久化格式。
    """

    definition: FormulaDefinition
    expressions: dict[str, _Expression]


def compile_formula(definition: FormulaDefinition) -> CompiledFormula:
    """
    完整解析公式；非法文本抛出带行列的 FormulaError。
    """
    try:
        return _compile(definition)
    except RecursionError:
        _fail(_Token("", 1, 1), "complexity", "表达式或依赖链过深，请减少计算层次。")


def _valid_name(name: str) -> bool:
    return name.isidentifier() and name.upper() not in _RESERVED


def _finite(value: float) -> bool:
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _check_parameter(parameter: FormulaParameter, value: Scalar, token: _Token, field: str) -> None:
    if not _finite(value) or (parameter.type == "integer" and type(value) is not int):
        _fail(
            token,
            "parameter",
            f"参数 {parameter.name} 必须是声明的有限{'整数' if parameter.type == 'integer' else '数值'}。",
            field,
        )
    if not parameter.minimum <= value <= parameter.maximum:
        _fail(token, "parameter", f"参数 {parameter.name} 超出包含上下界的声明范围。", field)


def _compile(definition: FormulaDefinition) -> CompiledFormula:
    parser = _Parser(definition.source)
    parameter_names: set[str] = set()
    for index, parameter in enumerate(definition.parameters):
        token = next((token for token in parser.tokens if token.text == parameter.name), _Token("", 1, 1))
        field = f"parameters.{index}"
        if not _valid_name(parameter.name) or parameter.name in parameter_names:
            _fail(token, "parameter", "参数名无效、重复或使用保留名称。", f"{field}.name")
        parameter_names.add(parameter.name)
        for attribute in ("minimum", "maximum", "default"):
            _check_parameter(parameter, getattr(parameter, attribute), token, f"{field}.{attribute}")
    for index, output in enumerate(definition.outputs):
        if not _valid_name(output.name):
            _fail(_Token(output.name, 1, 1), "output", "输出名无效或使用保留名称。", f"outputs.{index}.name")
    expressions: dict[str, _Expression] = {}
    named_outputs: dict[str, _Token] = {}
    parameters = {parameter.name for parameter in definition.parameters}
    while parser.current.text:
        name = parser.current
        named = name.text.isidentifier() and parser.tokens[parser.index + 1].text in {":", ":="}
        if named:
            if not _valid_name(name.text):
                _fail(name, "syntax", "变量或输出不能使用保留名称。")
            parser.take()
            if parser.take().text == ":":
                named_outputs[name.text] = name
        else:
            if named_outputs or len(definition.outputs) != 1:
                _fail(name, "output", "末尾单表达式须作为唯一输出，并显式声明一个输出名。", "outputs")
            name = _Token(definition.outputs[0].name, name.line, name.column)
            named_outputs[name.text] = name
        if name.text in expressions or name.text in parameters:
            _fail(name, "duplicate_name", f"名称 {name.text} 重复声明。")
        expressions[name.text] = parser.expression()
        if parser.current.text:
            parser.expect(";")
        if not named and parser.current.text:
            _fail(parser.current, "syntax", "单表达式只能位于公式末尾。")
    declared = {output.name for output in definition.outputs}
    for name, token in named_outputs.items():
        if name not in declared:
            _fail(token, "output", f"输出 {name} 未声明类型。", "outputs")
    for name in declared - named_outputs.keys():
        _fail(_Token(name, 1, 1), "output", f"声明的输出 {name} 在文本中不存在。", "outputs")
    if not declared or len(declared) != len(definition.outputs):
        _fail(_Token("", 1, 1), "output", "必须声明输出，且名称不能重复。", "outputs")

    visiting: set[str] = set()
    visited: set[str] = set()

    def check(expression: _Expression) -> None:
        token = expression.token
        if token.text.isidentifier() and not expression.children:
            name = token.text
            if name in parameters:
                return
            if name in visiting:
                _fail(token, "cycle", f"变量 {name} 形成循环引用。")
            if name not in expressions:
                if name.upper() in _INPUTS:
                    _fail(token, "unsupported_input", f"当前常量试算尚不支持行情输入 {name}。")
                _fail(token, "unknown_name", f"名称 {name} 未定义。")
            if name not in visited:
                visiting.add(name)
                check(expressions[name])
                visiting.remove(name)
                visited.add(name)
        for child in expression.children:
            check(child)

    for name, expression in expressions.items():
        visiting.add(name)
        check(expression)
        visiting.remove(name)
        visited.add(name)
    return CompiledFormula(definition, expressions)


def evaluate_formula(compiled: CompiledFormula, trial: FormulaTrial) -> FormulaResult:
    """
    只求选定输出依赖的常量表达式，返回完整实际参数。
    """
    try:
        return _evaluate(compiled, trial)
    except RecursionError:
        _fail(_Token("", 1, 1), "complexity", "表达式或依赖链过深，请减少计算层次。")
    except FormulaError as exc:
        raise FormulaError(exc.diagnostic.model_copy(update={"output": trial.output})) from None


def resolve_parameters(
    compiled: CompiledFormula, overrides: dict[str, Scalar], *, explicit: bool = False
) -> dict[str, Scalar]:
    """
    校验并复制完整实际参数；显式模式要求每项参数均给出，用于保存预设。
    """
    parameters = {parameter.name: parameter.default for parameter in compiled.definition.parameters}
    extra = overrides.keys() - parameters.keys()
    missing = parameters.keys() - overrides.keys() if explicit else set()
    if extra or missing:
        name = min(extra or missing)
        _fail(_Token(name, 1, 1), "parameter", f"{'未知' if extra else '缺少显式'}参数 {name}。", f"parameters.{name}")
    for parameter in compiled.definition.parameters:
        token = next(
            (token for token in _tokens(compiled.definition.source) if token.text == parameter.name), _Token("", 1, 1)
        )
        _check_parameter(
            parameter, overrides.get(parameter.name, parameter.default), token, f"parameters.{parameter.name}"
        )
    parameters.update(overrides)
    return parameters


def _evaluate(compiled: CompiledFormula, trial: FormulaTrial) -> FormulaResult:
    parameters = resolve_parameters(compiled, trial.parameters)
    values: dict[str, float] = {}

    def finite(value: float, token: _Token) -> float:
        if not math.isfinite(value):
            _fail(token, "overflow", "数值溢出，不能得到有限双精度结果。")
        return value

    def evaluate(expression: _Expression) -> float:
        token = expression.token
        if not expression.children:
            if token.text in parameters:
                return finite(float(parameters[token.text]), token)
            if token.text in compiled.expressions:
                if token.text not in values:
                    values[token.text] = evaluate(compiled.expressions[token.text])
                return values[token.text]
            return finite(float(token.text), token)
        left = evaluate(expression.children[0])
        if len(expression.children) == 1:
            if token.text.upper() == "NOT":
                return float(not left)
            return -left if token.text == "-" else left
        right = evaluate(expression.children[1])
        if token.text == "/" and right == 0:
            _fail(token, "division_by_zero", "除数为零，当前输出不可计算。")
        if token.text.upper() == "AND":
            return float(bool(left) and bool(right))
        if token.text.upper() == "OR":
            return float(bool(left) or bool(right))
        operations = {
            "+": operator.add,
            "-": operator.sub,
            "*": operator.mul,
            "/": operator.truediv,
            "=": operator.eq,
            "<>": operator.ne,
            "<": operator.lt,
            ">": operator.gt,
            "<=": operator.le,
            ">=": operator.ge,
        }
        return finite(float(operations[token.text](left, right)), token)

    output = next((output for output in compiled.definition.outputs if output.name == trial.output), None)
    if output is None:
        _fail(_Token(trial.output, 1, 1), "output", "必须选择一个已声明的输出。", "output")
    value = evaluate(compiled.expressions[output.name])
    if output.kind == "signal" and value not in {0, 1}:
        _fail(compiled.expressions[output.name].token, "invalid_signal", "信号最终值必须严格为 0 或 1。")
    return FormulaResult(output=output.name, kind=output.kind, value=value, parameters=parameters)
