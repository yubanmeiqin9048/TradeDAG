from __future__ import annotations

import math
import re
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

from tradedag_sdk.types import Problem, Rejected

from .models import Definition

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
    "竞价未匹配额": "auction_unmatched_amount",
    "竞价未匹配比": "auction_unmatched_ratio",
    "当日主力净流入": "main_net_inflow",
    "折溢价率": "premium_rate",
    "DYNAINFO(3)": "previous_close",
    "DYNAINFO(4)": "open",
    "DYNAINFO(5)": "high",
    "DYNAINFO(6)": "low",
    "DYNAINFO(7)": "last",
    "DYNAINFO(8)": "volume_shares",
    "DYNAINFO(10)": "amount",
    "DYNAINFO(14)": "change_rate",
    "DYNAINFO(15)": "auction_amount",
    "DYNAINFO(54)": "iopv",
}
FACTS = {
    "CAPITAL": "circulating_shares",
    "TOTALCAPITAL": "total_shares",
    "FINANCE(42)": "listing_date",
    "涨停价": "upper_limit",
    "跌停价": "lower_limit",
}
STATIC_FIELDS = {
    "FINANCE(3)": "security_type",
}
ETF_QUOTE_FIELDS = ("last", "iopv")


def current_quote_fields(symbol: str) -> tuple[str, ...]:
    """
    返回即时行情公式标识符依赖的实时报价字段名集合。
    """
    if symbol in ("DYNAINFO(54)", "折溢价率"):
        return ETF_QUOTE_FIELDS
    if symbol in CURRENT:
        return (CURRENT[symbol],)
    return ()


TEXT_FUNCTIONS = {"CODELIKE", "NAMELIKE", "NAMEINCLUDE", "INBLOCK"}
POSITION = {
    "持仓成本价": "cost_price",
    "持仓收益率": "return_pct",
    "持有交易日数": "held_days",
    "买入以来最高价": "holding_high",
}
EVENT_FIELDS = {"收盘封板": "sealed", "开板次数": "broken_count", "收盘封单额": "seal_amount", "上榜": "dragon_board"}
WINDOWS: frozenset[str] = frozenset({"REF", "MA", "SUM", "COUNT", "HHV", "LLV", "EMA", "SMA", "STD", "HOD", "LOD"})
SERIES_FUNCTIONS: frozenset[str] = WINDOWS | frozenset({"CROSS", "LONGCROSS", "BARSCOUNT", "BARSLASTCOUNT"})
VARIADIC_MIN_ARITY = {"COALESCE": 2}

_DYNAINFO_CODE_LABELS: dict[int, str] = {
    3: "昨收",
    4: "今开",
    5: "最高",
    6: "最低",
    7: "现价",
    8: "总量（手）",
    10: "总金额（元）",
    14: "涨跌幅比例（0.05 表示 5%）",
    15: "开盘金额（元）",
    54: "基金实时参考净值（IOPV，仅场内 ETF）",
}
_FINANCE_CODE_LABELS: dict[int, str] = {
    3: "沪深品种类型（0 指数、1 主板、3 创业板、4 科创板、7 基金/场内 ETF）",
    42: "上市自然日数",
}


def _dynainfo_codes() -> list[int]:
    return sorted(int(name[9:-1]) for name in CURRENT if name.startswith("DYNAINFO("))


def _finance_codes() -> list[int]:
    return sorted(int(name[8:-1]) for name in (*FACTS, *STATIC_FIELDS) if name.startswith("FINANCE("))


def _format_code_summary(prefix: str, codes: list[int], labels: dict[int, str]) -> str:
    items = "、".join(f"{code} {labels.get(code, str(code))}" for code in codes)
    return f"{prefix}，N 为固定编号：{items}"


@dataclass(frozen=True)
class FunctionSpecMeta:
    """
    公式语言内置函数元数据，用于解析校验、补全与语法速查共享单一事实来源。
    """

    name: str
    params: tuple[str, ...]
    summary: str
    min_params: int | None = None


@dataclass(frozen=True)
class FieldSpecMeta:
    """
    公式语言内置字段元数据，用于着色、补全与语法速查共享单一事实来源。
    """

    name: str
    group: str
    summary: str
    keywords: tuple[str, ...] = ()


FUNCTION_SPECS: tuple[FunctionSpecMeta, ...] = (
    FunctionSpecMeta("MA", ("X", "N"), "N 周期简单移动平均"),
    FunctionSpecMeta("EMA", ("X", "N"), "N 周期指数移动平均"),
    FunctionSpecMeta("SMA", ("X", "N", "M"), "加权移动平均，M 为 1 至 N"),
    FunctionSpecMeta("REF", ("X", "N"), "N 周期前的值"),
    FunctionSpecMeta("HHV", ("X", "N"), "近 N 周期最高值"),
    FunctionSpecMeta("LLV", ("X", "N"), "近 N 周期最低值"),
    FunctionSpecMeta("SUM", ("X", "N"), "近 N 周期累加，N=0 从窗口首个有效值累计，支持序列周期"),
    FunctionSpecMeta("BARSCOUNT", ("X",), "窗口首个有效值至当前的周期数"),
    FunctionSpecMeta("BARSLASTCOUNT", ("条件",), "连续成立的周期数；窗口内无法确定起点时不可计算"),
    FunctionSpecMeta("COUNT", ("条件", "N"), "近 N 周期条件成立次数"),
    FunctionSpecMeta("STD", ("X", "N"), "估算标准差，N 不小于 2"),
    FunctionSpecMeta("HOD", ("X", "N"), "当前值在近 N 周期内的高值名次，1 为最高，N=0 从窗口首个有效值起"),
    FunctionSpecMeta("LOD", ("X", "N"), "当前值在近 N 周期内的低值名次，1 为最低，N=0 从窗口首个有效值起"),
    FunctionSpecMeta("CROSS", ("A", "B"), "A 在末根上穿 B"),
    FunctionSpecMeta("LONGCROSS", ("A", "B", "N"), "前 N 周期 A 严格小于 B，末根上穿 B"),
    FunctionSpecMeta("BETWEEN", ("A", "B", "C"), "A 介于 B 和 C 之间，包含两端，顺序不限"),
    FunctionSpecMeta("IF", ("条件", "A", "B"), "条件非 0 取 A，否则取 B"),
    FunctionSpecMeta(
        "COALESCE",
        ("X", "Y"),
        "依次取首个非缺失输入；仅回退输入缺失，不掩盖行情读取故障",
        min_params=VARIADIC_MIN_ARITY["COALESCE"],
    ),
    FunctionSpecMeta("ABS", ("X",), "绝对值"),
    FunctionSpecMeta("MIN", ("A", "B"), "较小值"),
    FunctionSpecMeta("MAX", ("A", "B"), "较大值"),
    FunctionSpecMeta(
        "ZTPRICE", ("基准价", "涨幅比例"), "按最小报价单位四舍五入计算涨停价，例如 ZTPRICE(REF(C,1), 0.1)"
    ),
    FunctionSpecMeta(
        "DTPRICE", ("基准价", "跌幅比例"), "按最小报价单位四舍五入计算跌停价，例如 DTPRICE(REF(C,1), 0.1)"
    ),
    FunctionSpecMeta("CONST", ("X",), "取序列末值作为常量"),
    FunctionSpecMeta(
        "DYNAINFO",
        ("N",),
        _format_code_summary("即时行情", _dynainfo_codes(), _DYNAINFO_CODE_LABELS),
    ),
    FunctionSpecMeta(
        "FINANCE",
        ("N",),
        _format_code_summary("证券资料", _finance_codes(), _FINANCE_CODE_LABELS),
    ),
    FunctionSpecMeta("CODELIKE", ("'前缀'",), "证券代码以该文本开头"),
    FunctionSpecMeta("NAMELIKE", ("'前缀'",), "证券名称以该文本开头"),
    FunctionSpecMeta("NAMEINCLUDE", ("'文本'",), "证券名称包含该文本"),
    FunctionSpecMeta("INBLOCK", ("'板块名'",), "精确匹配所属板块（行业、概念、风格、地区等），例如 INBLOCK('云服务')"),
)
ARITY: dict[str, int] = {spec.name: len(spec.params) for spec in FUNCTION_SPECS}

FIELD_SPECS: tuple[FieldSpecMeta, ...] = (
    FieldSpecMeta("上榜", "extension", "已收盘日线是否上龙虎榜，最多 60 日，榜单未公布时不可计算"),
    FieldSpecMeta("收盘封板", "extension", "已收盘交易日是否封板，覆盖未知时不可计算"),
    FieldSpecMeta("开板次数", "extension", "已收盘交易日开板次数，包含回封"),
    FieldSpecMeta("收盘封单额", "extension", "已收盘交易日封单额（元）"),
    FieldSpecMeta("买入以来最高价", "position", "最早剩余买入批次起的不复权最高价"),
    FieldSpecMeta(
        "竞价未匹配额",
        "facts",
        "当日 9:25 开盘集合竞价未匹配净额（元，买余为正、卖余为负，指数不适用）",
        ("竞价", "未匹配额", "未匹配", "买压", "卖压"),
    ),
    FieldSpecMeta(
        "竞价未匹配比",
        "facts",
        "当日 9:25 开盘集合竞价未匹配净量与已匹配量之比（比例口径，-0.03 表示 -3%，可用 -3% 直接比较，指数不适用）",
        ("竞价", "未匹配比", "未匹配", "买压", "卖压"),
    ),
    FieldSpecMeta("当日主力净流入", "facts", "当日主力净流入（元）"),
    FieldSpecMeta(
        "折溢价率",
        "facts",
        "场内 ETF 最新价相对实时 IOPV 的折价或溢价比例（最新价 / IOPV - 1，0.015 表示 1.5%，可用 1.5% 直接比较）",
        ("溢价率", "折价率", "折溢价"),
    ),
    FieldSpecMeta("涨停价", "facts", "当日涨停价（元，指数不适用）", ("涨停",)),
    FieldSpecMeta("跌停价", "facts", "当日跌停价（元，指数不适用）", ("跌停",)),
    FieldSpecMeta("C", "history", "收盘价", ("收盘价", "收盘")),
    FieldSpecMeta("CLOSE", "history", "收盘价"),
    FieldSpecMeta("O", "history", "开盘价", ("开盘价", "开盘")),
    FieldSpecMeta("OPEN", "history", "开盘价"),
    FieldSpecMeta("H", "history", "最高价", ("最高价", "最高")),
    FieldSpecMeta("HIGH", "history", "最高价"),
    FieldSpecMeta("L", "history", "最低价", ("最低价", "最低")),
    FieldSpecMeta("LOW", "history", "最低价"),
    FieldSpecMeta("V", "history", "成交量（手）", ("成交量", "成交股数")),
    FieldSpecMeta("VOL", "history", "成交量（手）"),
    FieldSpecMeta("AMOUNT", "history", "成交额（元）", ("成交额",)),
    FieldSpecMeta("CAPITAL", "facts", "流通股本（手）", ("流通股本", "流通盘")),
    FieldSpecMeta("TOTALCAPITAL", "facts", "总股本（手）", ("总股本",)),
    FieldSpecMeta("持仓成本价", "position", "含费成本（元/股），仅持仓上下文"),
    FieldSpecMeta("持仓收益率", "position", "比例口径（0.05 表示 5%，可用 5% 直接比较），仅持仓上下文"),
    FieldSpecMeta("持有交易日数", "position", "买入当天为 0，仅持仓上下文"),
)
KEYWORD_SPECS: tuple[tuple[str, str], ...] = (
    ("AND", "且"),
    ("OR", "或"),
    ("NOT", "非"),
)
_LANGUAGE_SNIPPETS: tuple[dict[str, Any], ...] = (
    {
        "token": "DYNAINFO(3)",
        "group": "即时行情",
        "label": "昨收价",
        "description": "有效昨日收盘价（元）",
        "keywords": ["昨收", "前收盘价"],
    },
    {
        "token": "DYNAINFO(4)",
        "group": "即时行情",
        "label": "开盘价",
        "description": "当日开盘价（元）",
        "keywords": ["开盘价", "今开", "开盘"],
    },
    {
        "token": "DYNAINFO(5)",
        "group": "即时行情",
        "label": "当日最高价",
        "description": "当日最高价（元）",
        "keywords": ["最高价", "最高"],
    },
    {
        "token": "DYNAINFO(6)",
        "group": "即时行情",
        "label": "当日最低价",
        "description": "当日最低价（元）",
        "keywords": ["最低价", "最低"],
    },
    {
        "token": "DYNAINFO(7)",
        "group": "即时行情",
        "label": "最新价",
        "description": "当前最新成交价（元）",
        "keywords": ["现价", "最新"],
    },
    {
        "token": "DYNAINFO(8)",
        "group": "即时行情",
        "label": "当日成交量（手）",
        "description": "当日累计成交手数（百股）",
        "keywords": ["成交量", "总手", "成交股数"],
    },
    {
        "token": "DYNAINFO(10)",
        "group": "即时行情",
        "label": "当日成交额",
        "description": "当日累计成交额（元）",
        "keywords": ["成交额", "总额"],
    },
    {
        "token": "DYNAINFO(14)",
        "group": "即时行情",
        "label": "涨跌幅",
        "description": "相对昨收涨跌幅（比例口径，0.05 表示 5%）",
        "keywords": ["涨跌幅", "涨幅"],
    },
    {
        "token": "DYNAINFO(15)",
        "group": "即时行情",
        "label": "竞价成交额",
        "description": "当日 09:25 集合竞价成交额（元）",
        "keywords": ["开盘金额", "竞价金额", "竞价"],
    },
    {
        "token": "DYNAINFO(54)",
        "group": "即时行情",
        "label": "IOPV",
        "description": "场内 ETF 盘中实时参考净值（元/份），非 ETF 或缺少有效正值时不可计算",
        "keywords": ["IOPV", "参考净值", "基金净值", "净值"],
    },
    {
        "token": "FINANCE(3)",
        "group": "证券资料",
        "label": "品种类型",
        "description": "沪深品种类型：0 指数、1 主板、3 创业板、4 科创板、7 基金/场内 ETF",
        "keywords": ["ETF", "场内ETF", "基金", "品种", "主板", "创业板", "科创板"],
    },
    {
        "token": "FINANCE(42)",
        "group": "证券资料",
        "label": "上市自然日数",
        "description": "按自然日计算的上市天数，上市当日为 0",
        "keywords": ["上市天数", "上市"],
    },
)
PRIORITY = {"OR": 1, "AND": 2, ">": 3, "=": 3, "<>": 3, "<": 3, ">=": 3, "<=": 3, "+": 4, "-": 4, "*": 5, "/": 5}
RESERVED = (
    set(HISTORY | EVENT_FIELDS | CURRENT | FACTS | STATIC_FIELDS | POSITION | ARITY | PRIORITY)
    | TEXT_FUNCTIONS
    | {"NOT"}
)


def language_catalog() -> dict[str, Any]:
    """
    导出公式语言内置符号、函数签名、序列函数与编码目录，供前端词法分析、补全与速查共享单一事实来源。
    """
    return {
        "history": list(HISTORY),
        "current_symbols": [name for name in CURRENT if not name.startswith("DYNAINFO(")],
        "fact_symbols": [
            *[name for name in FACTS if not name.startswith("FINANCE(")],
            *[name for name in STATIC_FIELDS if not name.startswith("FINANCE(")],
        ],
        "position": list(POSITION),
        "event_fields": list(EVENT_FIELDS),
        "dynainfo_codes": _dynainfo_codes(),
        "finance_codes": _finance_codes(),
        "arity": dict(ARITY),
        "variadic_min_arity": dict(VARIADIC_MIN_ARITY),
        "text_functions": sorted(TEXT_FUNCTIONS),
        "series_functions": sorted(SERIES_FUNCTIONS),
        "functions": [
            {
                "name": spec.name,
                "params": list(spec.params),
                "min_params": spec.min_params,
                "summary": spec.summary,
            }
            for spec in FUNCTION_SPECS
        ],
        "fields": [
            {
                "name": spec.name,
                "group": spec.group,
                "summary": spec.summary,
                "keywords": list(spec.keywords),
            }
            for spec in FIELD_SPECS
        ],
        "keywords": [{"name": name, "summary": summary} for name, summary in KEYWORD_SPECS],
        "snippets": [
            {
                "token": item["token"],
                "group": item["group"],
                "label": item["label"],
                "description": item["description"],
                "keywords": list(item["keywords"]),
            }
            for item in _LANGUAGE_SNIPPETS
        ],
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
                    codes = "、".join(str(c) for c in _dynainfo_codes())
                    raise self.fail(token, f"DYNAINFO 仅支持编码 {codes}", unsupported=True)
                node = Expr(token, field)
            elif word == "FINANCE":
                code = args[0].value
                if code is None or not float(code).is_integer():
                    raise self.fail(token, "FINANCE 编码必须是固定整数或本次标量参数")
                field = f"FINANCE({int(code)})"
                if field not in FACTS and field not in STATIC_FIELDS:
                    codes = "、".join(str(c) for c in _finance_codes())
                    raise self.fail(token, f"FINANCE 仅支持编码 {codes}", unsupported=True)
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
        elif (
            word in HISTORY
            or word in EVENT_FIELDS
            or word in CURRENT
            or word in FACTS
            or word in STATIC_FIELDS
            or word in POSITION
        ):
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
