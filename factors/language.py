"""
将公式解析为共享的表达式节点；符号只能引用此前声明的参数、字段或表达式。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

from contracts.common import Problem, Rejected
from contracts.formulas import Definition

IDENT = r"[^\W\d]\w*"
NUMBER = r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?%?"
STRING = r"'[^'\r\n]*'|\"[^\"\r\n]*\""
TOKEN = re.compile(rf"\s+|\{{[^{{}}]*\}}|{STRING}|{NUMBER}|{IDENT}|:=|<>|>=|<=|.", re.DOTALL)
HISTORY = {
    "C": "close",
    "CLOSE": "close",
    "L": "low",
    "LOW": "low",
    "H": "high",
    "HIGH": "high",
    "O": "open",
    "OPEN": "open",
    "VOL": "volume_shares",
    "V": "volume_shares",
    "AMOUNT": "amount",
}
CURRENT = {
    "竞价最终价": "auction_price",
    "当日主力净流入": "main_net_inflow",
    "DYNAINFO(3)": "previous_close",
    "DYNAINFO(4)": "open",
    "DYNAINFO(5)": "high",
    "DYNAINFO(6)": "low",
    "DYNAINFO(7)": "last",
    "DYNAINFO(8)": "volume_shares",
    "DYNAINFO(10)": "amount",
    "DYNAINFO(14)": "change_pct",
    "DYNAINFO(15)": "auction_amount",
    "DYNAINFO(54)": "upper_limit",
    "DYNAINFO(55)": "lower_limit",
}
FACTS = {
    "CAPITAL": "circulating_shares",
    "TOTALCAPITAL": "total_shares",
    "FINANCE(42)": "listing_date",
}
TEXT_FUNCTIONS = {"CODELIKE", "NAMELIKE", "NAMEINCLUDE", "INBLOCK"}
POSITION = {
    "持仓成本价": "cost_price",
    "持仓收益率": "return_pct",
    "持有交易日数": "held_days",
    "买入以来最高价": "holding_high",
}
EVENT_FIELDS = {"收盘封板": "sealed", "开板次数": "broken_count", "收盘封单额": "seal_amount", "上榜": "dragon_board"}
ARITY = {
    "MA": 2,
    "CROSS": 2,
    "LONGCROSS": 3,
    "BETWEEN": 3,
    "BARSCOUNT": 1,
    "EMA": 2,
    "SMA": 3,
    "IF": 3,
    "REF": 2,
    "LLV": 2,
    "HHV": 2,
    "ABS": 1,
    "MIN": 2,
    "MAX": 2,
    "CONST": 1,
    "SUM": 2,
    "COUNT": 2,
    "BARSLASTCOUNT": 1,
    "DYNAINFO": 1,
    "FINANCE": 1,
    "STD": 2,
    "COALESCE": 2,
    "CODELIKE": 1,
    "NAMELIKE": 1,
    "NAMEINCLUDE": 1,
    "INBLOCK": 1,
}
VARIADIC_MIN_ARITY = {"COALESCE": 2}
PRIORITY = {"OR": 1, "AND": 2, ">": 3, "=": 3, "<>": 3, "<": 3, ">=": 3, "<=": 3, "+": 4, "-": 4, "*": 5, "/": 5}
RESERVED = set(HISTORY | EVENT_FIELDS | CURRENT | FACTS | POSITION | ARITY | PRIORITY) | TEXT_FUNCTIONS | {"NOT"}


def language_catalog() -> dict[str, Any]:
    """
    导出公式语言内置符号、函数参数个数及编码目录，供前端词法分析与同步校验作为单一事实来源。
    """
    return {
        "history": list(HISTORY),
        "current_symbols": [name for name in CURRENT if not name.startswith("DYNAINFO(")],
        "fact_symbols": [name for name in FACTS if not name.startswith("FINANCE(")],
        "position": list(POSITION),
        "event_fields": list(EVENT_FIELDS),
        "dynainfo_codes": sorted(int(name[9:-1]) for name in CURRENT if name.startswith("DYNAINFO(")),
        "finance_codes": sorted(int(name[8:-1]) for name in FACTS if name.startswith("FINANCE(")),
        "arity": dict(ARITY),
        "variadic_min_arity": dict(VARIADIC_MIN_ARITY),
        "text_functions": sorted(TEXT_FUNCTIONS),
    }


@dataclass(frozen=True)
class Token:
    """
    保留源文本中的一基行列；标识符按大小写无关的名称解析。
    """

    text: str
    line: int
    column: int


@dataclass(eq=False, frozen=True)
class Expr:
    """
    不可执行的表达式；常量或参数的数值只在本次编译中固定。
    """

    token: Token
    op: str
    args: tuple[Expr, ...] = ()
    value: float | None = None


def _tokens(text: str) -> list[Token]:
    result = []
    line = column = 1
    for match in TOKEN.finditer(text):
        word = match[0]
        if not word.isspace() and not (word.startswith("{") and word.endswith("}")):
            result.append(Token(word if re.fullmatch(STRING, word) else word.upper(), line, column))
        if "\n" in word:
            line += word.count("\n")
            column = len(word.rsplit("\n", 1)[1]) + 1
        else:
            column += len(word)
    return [*result, Token("", line, column), Token("", line, column)]


class _Parser:
    def __init__(
        self,
        definition: Definition,
        parameters: Mapping[str, float | None],
        *,
        external_variables: AbstractSet[str] = frozenset(),
    ):
        self.definition = definition
        self.parameters: dict[str, float] = {}
        self.dynamic_parameters: dict[str, str] = {}
        for name, value in parameters.items():
            upper = name.upper()
            if value is None:
                self.dynamic_parameters[upper] = name
            else:
                self.parameters[upper] = value
        self.external_variables: dict[str, str] = {name.upper(): name for name in external_variables}
        self.tokens = _tokens(definition.text)
        self.index = 0
        self.names: dict[str, Expr] = {}
        self.outputs: dict[str | None, Expr] = {}
        self.output: str | None = None

    @property
    def current(self) -> Token:
        return self.tokens[self.index]

    def fail(self, token: Token, message: str, *, unsupported: bool = False) -> Rejected:
        return Rejected(
            Problem(
                "unsupported" if unsupported else "invalid",
                message,
                formula_id=self.definition.formula_id,
                output=self.output,
                line=token.line,
                column=token.column,
                field=token.text,
            )
        )

    def take(self) -> Token:
        token = self.current
        self.index += 1
        return token

    def expect(self, word: str) -> None:
        if self.current.text != word:
            raise self.fail(self.current, f"缺少 {word}")
        self.take()

    def expression(self, priority: int = 0) -> Expr:
        token = self.take()
        word = token.text
        if re.fullmatch(NUMBER, word):
            val = float(word[:-1]) / 100.0 if word.endswith("%") else float(word)
            if not math.isfinite(val):
                raise self.fail(token, "常量不是有限数值")
            node = Expr(token, "constant", value=val)
        elif word in {"+", "-", "NOT"}:
            node = Expr(token, "unary" + word, (self.expression(3 if word == "NOT" else 6),))
        elif word == "(":
            node = self.expression()
            self.expect(")")
        elif word in TEXT_FUNCTIONS and self.current.text == "(":
            self.take()
            literal = self.take()
            if not re.fullmatch(STRING, literal.text) or not literal.text[1:-1].strip():
                raise self.fail(literal, f"{word} 需要引号包围的非空文本")
            self.expect(")")
            text = literal.text[1:-1]
            if word == "INBLOCK" and (not text.startswith("HY.") or not text[3:].strip()):
                raise self.fail(literal, "INBLOCK 仅支持 'HY.行业名'，行业名不能为空")
            node = Expr(token, f"{word}:{text}")
        elif self.current.text == "(" and re.fullmatch(IDENT, word):
            if word not in ARITY:
                raise self.fail(token, f"不支持函数 {word}", unsupported=True)
            self.take()
            args: list[Expr] = []
            if self.current.text != ")":
                args.append(self.expression())
                while self.current.text == ",":
                    self.take()
                    args.append(self.expression())
            self.expect(")")
            min_variadic = VARIADIC_MIN_ARITY.get(word)
            if min_variadic is not None:
                if len(args) < min_variadic:
                    raise self.fail(token, f"{word} 至少需要 {min_variadic} 个参数")
            elif len(args) != ARITY[word]:
                raise self.fail(token, f"{word} 需要 {ARITY[word]} 个参数")
            if word == "DYNAINFO":
                code = args[0].value
                if code is None or not float(code).is_integer():
                    raise self.fail(token, "DYNAINFO 编码必须是固定整数或本次标量参数")
                field = f"DYNAINFO({int(code)})"
                if field not in CURRENT:
                    raise self.fail(token, "DYNAINFO 仅支持编码 3、4、5、6、7、8、10、14、15、54、55", unsupported=True)
                node = Expr(token, field)
            elif word == "FINANCE":
                code = args[0].value
                if code is None or not float(code).is_integer():
                    raise self.fail(token, "FINANCE 编码必须是固定整数或本次标量参数")
                field = f"FINANCE({int(code)})"
                if field not in FACTS:
                    raise self.fail(token, "FINANCE 仅支持编码 42", unsupported=True)
                node = Expr(token, field)
            else:
                node = Expr(token, word, tuple(args))
        elif word in self.names:
            node = self.names[word]
        elif word in self.parameters:
            node = Expr(token, "constant", value=self.parameters[word])
        elif word in self.dynamic_parameters:
            node = Expr(token, f"PARAM:{self.dynamic_parameters[word]}")
        elif word in self.external_variables:
            node = Expr(token, f"VAR:{self.external_variables[word]}")
        elif word in HISTORY or word in EVENT_FIELDS or word in CURRENT or word in FACTS or word in POSITION:
            node = Expr(token, word)
        else:
            raise self.fail(token, "不支持的符号、语句或引用", unsupported=True)
        while PRIORITY.get(self.current.text, -1) >= priority:
            operator = self.take()
            right = self.expression(PRIORITY[operator.text] + 1)
            node = Expr(operator, operator.text, (node, right))
        return node

    def parse(self) -> dict[str | None, Expr]:
        declared = {output.name.upper(): output.name for output in self.definition.outputs}
        while self.current.text:
            name = self.current
            named = self.tokens[self.index + 1].text in {":=", ":"}
            if named:
                self.take()
                is_output = self.take().text == ":"
                if (
                    not re.fullmatch(IDENT, name.text)
                    or name.text in self.names
                    or name.text in self.parameters
                    or name.text in self.dynamic_parameters
                    or name.text in RESERVED
                ):
                    raise self.fail(name, "变量名重复或与保留名冲突")
                self.output = declared.get(name.text) if is_output else None
            elif len(declared) <= 1 and not self.outputs:
                self.output = next(iter(declared.values()), None)
            elif None not in self.outputs:
                self.output = None
            else:
                raise self.fail(name, "末尾表达式必须单独声明一个输出")
            value = self.expression()
            if named:
                if is_output and self.output is None:
                    raise self.fail(name, "输出未声明")
                self.names[name.text] = value
            if not named or self.output is not None:
                self.outputs[self.output] = value
            if self.current.text:
                self.expect(";")
            if not named and self.current.text:
                raise self.fail(self.current, "单表达式只能位于公式末尾")
        named_outputs = {key for key in self.outputs if key is not None}
        if not declared and None not in self.outputs:
            raise self.fail(self.current, "仅筛选公式须以未命名表达式结尾")
        if declared and named_outputs != set(declared.values()):
            raise self.fail(self.current, "输出与声明不一致")
        return self.outputs
