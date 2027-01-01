from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, with_config
from tradedag_sdk.types import (
    BEIJING,
    PRICE_TICK_ETF,
    PRICE_TICK_STOCK,
    SH_ETF_PREFIXES,
    SH_ETF_REQUIRED_SUFFIX,
    SH_INDEX_PREFIXES,
    SH_STOCK_PREFIXES,
    SZ_ETF_PREFIXES,
    SZ_INDEX_PREFIXES,
    SZ_STOCK_PREFIXES,
    Clock,
    PositionKey,
    Problem,
    ProblemCode,
    Rejected,
    Security,
    SecurityIdentity,
    Side,
    Subject,
    etf_market_for,
    is_etf_security,
    is_index_security,
    is_market_reference,
    is_ordinary_stock,
    market_for,
    price_tick,
    security_type_code,
    stock_market_for,
)

type SortOrder = Literal["asc", "desc"]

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


class Form(BaseModel):
    """
    管理调用与对外视图基类；拒绝未知字段，避免调用方把草稿或无关字段混入确认命令。
    """

    model_config = ConfigDict(extra="forbid")


class TerminalCheckView(Form):
    """
    终端连接过程中的单项检查结果，分别表达人工登录、账户身份核验与完整账户核对状态。
    """

    state: Literal["verified", "failed", "unverified", "pending"] = Field(
        description="检查状态：已通过、失败、未核验或待执行"
    )
    reason: str | None = Field(default=None, description="脱敏后的检查说明；通过时为空")


class TerminalSessionStatus(Form):
    """
    终端会话的连接、人工登录、绑定账户核验与完整账户核对状态，供插件页与状态接口统一展示恢复路径。
    """

    connection_state: Literal["unselected", "unavailable", "offline", "reconnecting", "connected", "blocked"] = Field(
        description="终端连接状态：未选用、插件不可用、离线等待用户连接、自动重连中、已连接或身份/核对受阻"
    )
    login: TerminalCheckView = Field(description="终端运行与人工登录检查结果")
    identity: TerminalCheckView = Field(description="绑定账户与交易日的身份核验结果")
    reconciliation: TerminalCheckView = Field(description="完整账户核对（活动、资金、持仓、冻结）结果")
    orders_blocked: bool = Field(description="当前是否阻止提交新委托；完整核对通过前固定为 true")
    checked_at: datetime | None = Field(default=None, description="最近一次当前会话核对时间；尚未核对为空")
    recovery_action: (
        Literal["select_plugin", "configure_plugin", "check_login", "verify_account", "connect", "reconcile"] | None
    ) = Field(default=None, description="建议用户执行的下一步恢复操作；已连接且核对通过时为空")
    recovery_hint: str | None = Field(default=None, description="面向用户的下一步操作提示；正常时为空")


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class HistoricalApproximations:
    """
    历史回测与画布回放的三项显式历史近似开关。

    `book_pricing` 默认开启；`static_facts`（静态行业、所属板块、ST 状态、场内 ETF 当日回转及特殊涨跌停比例近似）与
    `non_pit_sources`（非时点选股目录近似）默认关闭。
    """

    book_pricing: Annotated[
        bool,
        Field(description="盘口档位定价近似：无历史五档盘口时按最新价结合档位最小报价单位折算限价"),
    ] = True
    static_facts: Annotated[
        bool,
        Field(description="静态板块/行业、ST 与场内 ETF 属性近似：缺失历史当日快照时借用当前静态快照"),
    ] = False
    non_pit_sources: Annotated[
        bool,
        Field(description="非时点选股目录近似：允许使用非历史时点选股目录并按上市日期不晚于交易日过滤"),
    ] = False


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


def deadline_after(start: datetime, seconds: int) -> datetime:
    """
    从带时区的起点计算正整数秒期限，超过日期表示范围时取最后可表示时点。
    """
    try:
        return start + timedelta(seconds=seconds)
    except OverflowError:
        return datetime.max.replace(tzinfo=start.tzinfo)


@dataclass(frozen=True)
class Page[T]:
    """
    对完整结果的展示页。total 为过滤后分页前总数；refreshed_at 是读取时点。
    """

    items: tuple[T, ...]
    total: int
    refreshed_at: datetime


__all__ = [
    "BEIJING",
    "CHANGE_TOPICS",
    "PRICE_TICK_ETF",
    "PRICE_TICK_STOCK",
    "REFERENCE_INDICES",
    "SH_ETF_PREFIXES",
    "SH_ETF_REQUIRED_SUFFIX",
    "SH_INDEX_PREFIXES",
    "SH_STOCK_PREFIXES",
    "SZ_ETF_PREFIXES",
    "SZ_INDEX_PREFIXES",
    "SZ_STOCK_PREFIXES",
    "ChangeTopic",
    "Clock",
    "EntryImpact",
    "Form",
    "HistoricalApproximations",
    "Page",
    "PositionKey",
    "Problem",
    "ProblemCode",
    "Rejected",
    "Security",
    "SecurityIdentity",
    "Side",
    "SortOrder",
    "Subject",
    "TerminalCheckView",
    "TerminalSessionStatus",
    "deadline_after",
    "etf_market_for",
    "is_etf_security",
    "is_index_security",
    "is_market_reference",
    "is_ordinary_stock",
    "market_for",
    "price_tick",
    "security_rules_catalog",
    "security_type_code",
    "stock_market_for",
]
