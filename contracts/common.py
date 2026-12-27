"""
稳定身份和拒绝语义。字符串标识均不透明；金额用十进制元，价格元/股，委托数量为整股。
所有 datetime 由生产者提供带时区的时点，不以本机时区解释。
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Annotated, Any, Literal, Protocol

from pydantic import Field

BEIJING = timezone(timedelta(hours=8))

type ChangeTopic = Literal[
    "plans",
    "orders",
    "runs",
    "account",
    "workflows",
    "formulas",
    "watchlists",
    "status",
    "backtests",
]

CHANGE_TOPICS: tuple[ChangeTopic, ...] = (
    "plans",
    "orders",
    "runs",
    "account",
    "workflows",
    "formulas",
    "watchlists",
    "status",
    "backtests",
)

SH_STOCK_PREFIXES: tuple[str, ...] = ("600", "601", "603", "605", "688")
SZ_STOCK_PREFIXES: tuple[str, ...] = ("000", "001", "002", "003", "300", "301")
SH_ETF_PREFIXES: tuple[str, ...] = (
    "510",
    "511",
    "512",
    "513",
    "515",
    "516",
    "517",
    "518",
    "520",
    "526",
    "530",
    "551",
    "560",
    "561",
    "562",
    "563",
    "581",
    "588",
    "589",
)
SH_ETF_REQUIRED_SUFFIX = "0"
SZ_ETF_PREFIXES: tuple[str, ...] = ("158", "159")
SH_INDEX_PREFIXES: tuple[str, ...] = ("000", "880")
SZ_INDEX_PREFIXES: tuple[str, ...] = ("399",)
PRICE_TICK_STOCK = Decimal("0.01")
PRICE_TICK_ETF = Decimal("0.001")
REFERENCE_INDICES: tuple[tuple[Literal["SH", "SZ"], str, str], ...] = (
    ("SH", "000300", "沪深300（SH.000300）"),
    ("SH", "000001", "上证指数（SH.000001）"),
    ("SZ", "399001", "深证成指（SZ.399001）"),
    ("SZ", "399006", "创业板指（SZ.399006）"),
    ("SH", "000688", "科创50（SH.000688）"),
    ("SH", "000016", "上证50（SH.000016）"),
    ("SH", "000510", "中证A500（SH.000510）"),
    ("SH", "000905", "中证500（SH.000905）"),
    ("SH", "000852", "中证1000（SH.000852）"),
    ("SZ", "399303", "国证2000（SZ.399303）"),
)


def security_rules_catalog() -> dict[str, Any]:
    """
    导出沪深普通 A 股、场内 ETF、参考指数代码前缀与常用参考指数目录，供前端共享单一事实来源。
    """
    return {
        "sh_stock_prefixes": list(SH_STOCK_PREFIXES),
        "sz_stock_prefixes": list(SZ_STOCK_PREFIXES),
        "sh_etf_prefixes": list(SH_ETF_PREFIXES),
        "sh_etf_suffix": SH_ETF_REQUIRED_SUFFIX,
        "sz_etf_prefixes": list(SZ_ETF_PREFIXES),
        "sh_index_prefixes": list(SH_INDEX_PREFIXES),
        "sz_index_prefixes": list(SZ_INDEX_PREFIXES),
        "reference_indices": [
            {"market": market, "code": code, "label": label} for market, code, label in REFERENCE_INDICES
        ],
    }


@dataclass(frozen=True)
class EntryImpact:
    """
    定位一次图或公式保存影响的入口，同名入口按工作流和节点身份区分。
    """

    workflow_id: Annotated[str, Field(description="入口所属工作流身份")]
    workflow_name: Annotated[str, Field(description="保存时的工作流名称")]
    entry_id: Annotated[str, Field(description="跨修订稳定的入口身份")]
    entry_name: Annotated[str, Field(description="入口名称，删除时使用原名称")]
    change: Annotated[Literal["created", "updated", "deleted"], Field(description="新增、后续轮次依据改变或删除入口")]


class Clock(Protocol):
    """
    注入带时区墙钟和单调时钟，构造及读取不启动后台工作。
    """

    def now(self) -> datetime:
        """
        返回带时区的当前时刻。
        """
        ...

    def monotonic(self) -> float:
        """
        返回用于总预算与年龄判断的单调秒数。
        """
        ...


def deadline_after(start: datetime, seconds: int) -> datetime:
    """
    从带时区的起点计算正整数秒期限，超过日期表示范围时取最后可表示时点。
    """
    try:
        return start + timedelta(seconds=seconds)
    except OverflowError:
        return datetime.max.replace(tzinfo=start.tzinfo)


class SecurityIdentity(Protocol):
    """
    按交易所和六位代码表达证券身份的轻量只读协议，同时兼容宿主证券与终端证券。
    """

    @property
    def market(self) -> str: ...

    @property
    def code(self) -> str: ...


def _is_six_digit_code(code: str) -> bool:
    return isinstance(code, str) and len(code) == 6 and code.isascii() and code.isdigit()


def stock_market_for(code: str) -> Literal["SH", "SZ"] | None:
    """
    识别范围内的沪深普通 A 股代码所属交易所；不命中普通股票号段时返回空值。
    """
    if _is_six_digit_code(code):
        if code.startswith(SH_STOCK_PREFIXES):
            return "SH"
        if code.startswith(SZ_STOCK_PREFIXES):
            return "SZ"
    return None


def etf_market_for(code: str) -> Literal["SH", "SZ"] | None:
    """
    识别范围内的沪深二级市场竞价场内 ETF 代码所属交易所；沪市强制末位为 0 以排除一级市场申赎与认购代码。
    """
    if _is_six_digit_code(code):
        if code.startswith(SH_ETF_PREFIXES) and code[5] == SH_ETF_REQUIRED_SUFFIX:
            return "SH"
        if code.startswith(SZ_ETF_PREFIXES):
            return "SZ"
    return None


def market_for(code: str) -> Literal["SH", "SZ"] | None:
    """
    识别标的范围内的沪深普通 A 股或场内 ETF 代码所属交易所；范围外证券返回空值。
    """
    return stock_market_for(code) or etf_market_for(code)


def is_ordinary_stock(security: SecurityIdentity) -> bool:
    """
    判断证券是否为标的范围内的沪深普通 A 股。
    """
    return stock_market_for(security.code) == security.market


def is_etf_security(security: SecurityIdentity) -> bool:
    """
    判断证券是否为标的范围内的沪深二级市场竞价场内 ETF。
    """
    return etf_market_for(security.code) == security.market


def is_index_security(security: SecurityIdentity) -> bool:
    """
    识别行情公式与字段允许引用的沪深指数及板块指数（仅作比较基准，不参与交易与选股）。
    """
    code = security.code
    if not _is_six_digit_code(code):
        return False
    if security.market == "SH":
        return code.startswith(SH_INDEX_PREFIXES)
    if security.market == "SZ":
        return code.startswith(SZ_INDEX_PREFIXES)
    return False


def is_market_reference(security: SecurityIdentity) -> bool:
    """
    判断证券是否为行情读取支持的沪深普通 A 股、场内 ETF 或参考指数。
    """
    return market_for(security.code) == security.market or is_index_security(security)


def price_tick(security: SecurityIdentity) -> Decimal:
    """
    返回证券的最小报价步长（元）：场内 ETF 为 0.001 元，普通股票及其他品种为 0.01 元。
    """
    return PRICE_TICK_ETF if is_etf_security(security) else PRICE_TICK_STOCK


def security_type_code(security: SecurityIdentity) -> int:
    """
    返回通达信 FINANCE(3) 沪深品种类型编码：0 指数、1 主板、3 创业板、4 科创板、7 基金（场内 ETF）、9 其他。
    """
    if is_index_security(security):
        return 0
    if is_etf_security(security):
        return 7
    if is_ordinary_stock(security):
        if security.code.startswith(("300", "301")):
            return 3
        if security.code.startswith("688"):
            return 4
        return 1
    return 9


@dataclass(frozen=True)
class Security:
    """
    候选按市场和六位代码区分，不使用名称或来源作为身份。
    """

    market: Literal["SH", "SZ"]
    code: str
    name: Annotated[str | None, Field(description="证券简称，未知时为空，不参与身份匹配")] = field(
        default=None, compare=False
    )

    def __post_init__(self) -> None:
        if self.name is not None:
            object.__setattr__(self, "name", self.name.strip() or None)


@dataclass(frozen=True)
class PositionKey:
    """
    持仓沿用原单元归属；不同单元同股不可合并。
    """

    unit_id: str
    security: Security


type Subject = Security | PositionKey
type Side = Literal["buy", "sell"]


@dataclass(frozen=True)
class Problem:
    """
    HTTP 错误正文亦是此对象；可定位引用冲突、图校验及单对象计算错误。原因须脱敏。
    """

    code: Literal[
        "invalid",
        "not_found",
        "revision_conflict",
        "reference_conflict",
        "busy",
        "paused",
        "unauthorized",
        "expired",
        "timeout",
        "read_failed",
        "unsupported",
        "missing_input",
        "history_short",
        "warmup_short",
        "division_by_zero",
        "overflow",
        "insufficient_assets",
        "insufficient_evidence",
        "commit_unknown",
        "format_mismatch",
        "blocked",
    ]
    message: str
    workflow_id: str | None = None
    expected_revision_id: str | None = None
    current_revision_id: str | None = None
    node_id: str | None = None
    edge_id: str | None = None
    field: str | None = None
    formula_id: str | None = None
    output: str | None = None
    subject: Subject | None = None
    line: int | None = None
    column: int | None = None
    function: str | None = None
    parameter: str | None = None
    entry_id: Annotated[str | None, Field(description="发生问题的触发入口")] = None
    current_run_id: Annotated[str | None, Field(description="入口繁忙时指向正在运行的轮次")] = None
    revision_id: Annotated[str | None, Field(description="读取失败或不存在的工作流修订身份")] = None
    port_id: Annotated[str | None, Field(description="发生问题的端口身份")] = None
    current_draft_version: Annotated[int | None, Field(description="草稿暂存序号冲突时指向服务端最新草稿序号")] = None


class Rejected(Exception):
    """
    服务拒绝命令或不能提供查询事实；不以空集、零或布尔假替代失败。
    """

    def __init__(self, problem: Problem) -> None:
        super().__init__(problem.message)
        self.problem = problem


@dataclass(frozen=True)
class Page[T]:
    """
    对完整结果的展示页。total 为过滤后分页前总数；refreshed_at 是读取时点。
    """

    items: tuple[T, ...]
    total: int
    refreshed_at: datetime
