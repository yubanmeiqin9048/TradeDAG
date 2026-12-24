from __future__ import annotations

import json
from collections import Counter
from collections.abc import Mapping
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any, Literal

from pydantic_core import to_jsonable_python

from contracts.common import Rejected
from contracts.data import InputSpec
from contracts.formulas import (
    ConstantValue,
    Dependencies,
    ExpressionValue,
    FieldNamespace,
    FieldRefValue,
    FormulaOutputValue,
    SetStatValue,
    ValueSpec,
    ValueUnit,
)
from contracts.workflows import (
    CancelNode,
    ComputedField,
    ComputedFormulaOutputs,
    ComputeNode,
    Edge,
    Graph,
    Node,
    OpenOrdersNode,
    OrderEventSchedule,
    PositionsNode,
    RouteNode,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    TradeNode,
    TriggerNode,
    UnitRiskEventSchedule,
    UnitRiskNode,
    WatchlistEventSchedule,
    WatchlistNode,
)
from factors.language import POSITION
from factors.validation import Selection, compile_expression

DEFAULT_EXPRESSION_INPUT_SPEC = InputSpec("day", "none", False, 120)


def dump(value: object) -> str:
    """
    为公式引用等结构生成确定性 JSON 规范键，用于单轮内去重查找快照与静态校验对齐。

    :param value: 待规范化的合同数据对象。
    :return: 按键排序且不含 NaN 的紧凑 JSON 字符串。
    """
    return json.dumps(
        to_jsonable_python(value), ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    )


def expression_uses_stock_data(sel: Selection) -> bool:
    """
    判断编译后的表达式是否依赖单只证券行情、财务、持仓或代码级运算。
    """
    deps = sel.deps
    return bool(
        deps.history_fields
        or deps.current_fields
        or deps.fact_fields
        or deps.position_fields
        or deps.event_days
        or deps.board_days
        or deps.needs_sealed
        or deps.uses_stock_ops
    )


def is_breadth_only_deps(deps: Dependencies) -> bool:
    """
    判断依赖闭包是否仅包含全市场广度指标且不涉及任何单股数据或单股运算。
    """
    return bool(
        deps.breadth_fields
        and not deps.history_fields
        and not deps.current_fields
        and not deps.fact_fields
        and not deps.position_fields
        and not deps.event_days
        and not deps.board_days
        and not deps.needs_sealed
        and not deps.uses_stock_ops
    )


type FieldCategory = Literal[
    "market",
    "market_breadth",
    "source",
    "watchlist",
    "unit",
    "position",
    "trade",
    "open_order",
    "sort",
    "event",
    "computed",
]
UNIT_SCOPED_NAMESPACES: frozenset[FieldNamespace] = frozenset({"unit", "position", "trade", "open_order"})


@dataclass(frozen=True)
class WatchlistFieldMeta:
    """
    股票池入池快照中可供下游引用的显式命名字段元数据。
    """

    name: str
    unit: ValueUnit = "number"
    description: str = ""


@dataclass(frozen=True)
class StaticFieldSpec:
    """
    宿主内置的直接业务字段定义，明确命名空间、展示名、单位、表达式标识符及行情来源字段映射。
    """

    namespace: FieldNamespace
    field: str
    label: str
    category: FieldCategory
    unit: ValueUnit
    expression_token: str
    supports_security_override: bool = False
    description: str = ""
    quote_field: str | None = None
    fact_field: str | None = None
    history_field: str | None = None
    keywords: tuple[str, ...] = ()


@dataclass(frozen=True)
class ComputedFieldMeta:
    """
    静态图分析中追踪的命名计算字段来源元数据；同源去重、异源同名按 source_node_id 消歧。
    """

    source_node_id: str
    source_node_name: str
    name: str
    unit: ValueUnit = "number"
    data_backed: bool = True
    is_scalar: bool = True


@dataclass(frozen=True)
class AvailableFieldInfo:
    """
    面向用户与前端字段选择器的单个可用字段描述；仅在异源同名冲突时展示来源节点。
    """

    namespace: FieldNamespace
    field: str
    label: str
    display_label: str
    category: FieldCategory
    unit: ValueUnit
    expression_token: str
    source_node_id: str | None = None
    source_label: str | None = None
    disambiguate_source: bool = False
    supports_security_override: bool = False
    description: str = ""


MARKET_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "market",
        "bar_close",
        "收盘价(C)",
        "market",
        "yuan",
        "C",
        True,
        "历史 K 线末根收盘价（元）",
        history_field="close",
    ),
    StaticFieldSpec(
        "market",
        "bar_open",
        "开盘价(O)",
        "market",
        "yuan",
        "O",
        True,
        "历史 K 线末根开盘价（元）",
        history_field="open",
    ),
    StaticFieldSpec(
        "market",
        "bar_high",
        "最高价(H)",
        "market",
        "yuan",
        "H",
        True,
        "历史 K 线末根最高价（元）",
        history_field="high",
    ),
    StaticFieldSpec(
        "market", "bar_low", "最低价(L)", "market", "yuan", "L", True, "历史 K 线末根最低价（元）", history_field="low"
    ),
    StaticFieldSpec(
        "market",
        "bar_volume",
        "成交量(V)",
        "market",
        "shares",
        "V",
        True,
        "历史 K 线末根成交量（股；表达式 V 单位手）",
        history_field="volume_shares",
    ),
    StaticFieldSpec(
        "market",
        "bar_amount",
        "成交额(AMOUNT)",
        "market",
        "yuan",
        "AMOUNT",
        True,
        "历史 K 线末根成交额（元）",
        history_field="amount",
    ),
    StaticFieldSpec(
        "market",
        "last",
        "最新价",
        "market",
        "yuan",
        "DYNAINFO(7)",
        True,
        "当前最新成交价（元）",
        quote_field="last",
        keywords=("现价", "最新"),
    ),
    StaticFieldSpec(
        "market",
        "open",
        "今开价",
        "market",
        "yuan",
        "DYNAINFO(4)",
        True,
        "当日开盘价（元）",
        quote_field="open",
        keywords=("开盘价", "今开", "开盘"),
    ),
    StaticFieldSpec(
        "market",
        "high",
        "当日最高价",
        "market",
        "yuan",
        "DYNAINFO(5)",
        True,
        "当日最高价（元）",
        quote_field="high",
        keywords=("最高价", "最高"),
    ),
    StaticFieldSpec(
        "market",
        "low",
        "当日最低价",
        "market",
        "yuan",
        "DYNAINFO(6)",
        True,
        "当日最低价（元）",
        quote_field="low",
        keywords=("最低价", "最低"),
    ),
    StaticFieldSpec(
        "market",
        "previous_close",
        "昨收价",
        "market",
        "yuan",
        "DYNAINFO(3)",
        True,
        "有效昨日收盘价（元）",
        quote_field="previous_close",
        keywords=("昨收", "前收盘价"),
    ),
    StaticFieldSpec(
        "market",
        "change_pct",
        "涨跌幅",
        "market",
        "percent",
        "DYNAINFO(14)",
        True,
        "相对昨收涨跌幅（比例口径，0.05 表示 5%）",
        quote_field="change_pct",
        keywords=("涨幅",),
    ),
    StaticFieldSpec(
        "market",
        "volume_shares",
        "当日成交量",
        "market",
        "shares",
        "DYNAINFO(8)",
        True,
        "当日累计成交股数（股；表达式 DYNAINFO(8) 单位手）",
        quote_field="volume_shares",
        keywords=("成交股数", "成交量", "总手"),
    ),
    StaticFieldSpec(
        "market",
        "amount",
        "当日成交额",
        "market",
        "yuan",
        "DYNAINFO(10)",
        True,
        "当日累计成交额（元）",
        quote_field="amount",
        keywords=("成交额", "总额"),
    ),
    StaticFieldSpec(
        "market",
        "upper_limit",
        "涨停价",
        "market",
        "yuan",
        "DYNAINFO(54)",
        True,
        "当日涨停价（元，指数不适用）",
        quote_field="upper_limit",
        keywords=("涨停",),
    ),
    StaticFieldSpec(
        "market",
        "lower_limit",
        "跌停价",
        "market",
        "yuan",
        "DYNAINFO(55)",
        True,
        "当日跌停价（元，指数不适用）",
        quote_field="lower_limit",
        keywords=("跌停",),
    ),
    StaticFieldSpec(
        "market",
        "auction_price",
        "竞价最终价",
        "market",
        "yuan",
        "竞价最终价",
        True,
        "当日 09:25 最终集合竞价价格（元）",
        quote_field="auction_price",
    ),
    StaticFieldSpec(
        "market",
        "auction_amount",
        "竞价成交额",
        "market",
        "yuan",
        "DYNAINFO(15)",
        True,
        "当日 09:25 集合竞价成交额（元）",
        quote_field="auction_amount",
        keywords=("开盘金额", "竞价金额", "竞价"),
    ),
    StaticFieldSpec(
        "market",
        "main_net_inflow",
        "当日主力净流入",
        "market",
        "yuan",
        "当日主力净流入",
        True,
        "当日主力资金净流入（元）",
        quote_field="main_net_inflow",
    ),
    StaticFieldSpec(
        "market",
        "circulating_shares",
        "流通股本",
        "market",
        "shares",
        "CAPITAL",
        True,
        "当前流通股本（股；表达式 CAPITAL 单位手）",
        fact_field="circulating_shares",
    ),
    StaticFieldSpec(
        "market",
        "total_shares",
        "总股本",
        "market",
        "shares",
        "TOTALCAPITAL",
        True,
        "当前总股本（股；表达式 TOTALCAPITAL 单位手）",
        fact_field="total_shares",
    ),
    StaticFieldSpec(
        "market",
        "listing_days",
        "上市自然日数",
        "market",
        "days",
        "FINANCE(42)",
        True,
        "按自然日计算的上市天数，上市当日为 0",
        fact_field="listing_date",
        keywords=("上市天数", "上市"),
    ),
)

SOURCE_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "source",
        "strategy_hit_count",
        "来源策略命中数",
        "source",
        "number",
        "来源策略命中数",
        False,
        "按不同外部选股策略完整原始快照去重统计的命中数",
    ),
)

WATCHLIST_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "watchlist",
        "entry_price",
        "入池价格",
        "watchlist",
        "yuan",
        "入池价格",
        False,
        "入池时固定的最新成交价（元）；入池缺少报价时不可计算",
    ),
    StaticFieldSpec(
        "watchlist",
        "entry_rank",
        "入池名次",
        "watchlist",
        "number",
        "入池名次",
        False,
        "入池时记录的上游排序名次",
    ),
    StaticFieldSpec(
        "watchlist",
        "entry_score",
        "入池评分",
        "watchlist",
        "number",
        "入池评分",
        False,
        "入池时记录的上游排序得分",
    ),
    StaticFieldSpec(
        "watchlist",
        "days_in_watchlist",
        "入池天数",
        "watchlist",
        "days",
        "入池天数",
        False,
        "按北京时间自然日计算的入池天数，入池当日为 0",
    ),
    StaticFieldSpec(
        "watchlist",
        "elapsed_seconds_in_watchlist",
        "入池经过秒数",
        "watchlist",
        "seconds",
        "入池经过秒数",
        False,
        "自入池时刻起至今经过的秒数",
    ),
)

UNIT_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "unit",
        "total_assets",
        "单元总资产",
        "unit",
        "yuan",
        "单元总资产",
        False,
        "交易单元现金与当前全部持仓市值之和（元）",
    ),
    StaticFieldSpec(
        "unit",
        "available_cash",
        "单元可用资金",
        "unit",
        "yuan",
        "单元可用资金",
        False,
        "交易单元现金扣除在途买单预占后的可用资金（元）",
    ),
    StaticFieldSpec(
        "unit",
        "market_value",
        "单元持仓市值",
        "unit",
        "yuan",
        "单元持仓市值",
        False,
        "交易单元当前全部持仓按最新价计算的市值（元）",
    ),
    StaticFieldSpec(
        "unit",
        "holding_count",
        "单元持股数",
        "unit",
        "number",
        "单元持股数",
        False,
        "交易单元当前持有不同证券的只数",
    ),
    StaticFieldSpec(
        "unit",
        "remaining_holding_quota",
        "单元剩余持股名额",
        "unit",
        "number",
        "单元剩余持股名额",
        False,
        "交易单元最大持股数扣除持仓及在途买单占名额后的剩余名额",
    ),
    StaticFieldSpec(
        "unit",
        "total_position_pct",
        "当前总仓位",
        "unit",
        "percent",
        "当前总仓位",
        False,
        "交易单元持仓市值占单元总资产比例（比例口径，0.5 表示 50%）；缺估值或总资产非正时不可计算",
        keywords=("总仓位", "仓位"),
    ),
    StaticFieldSpec(
        "unit",
        "position_with_open_orders_pct",
        "含在途总仓位",
        "unit",
        "percent",
        "含在途总仓位",
        False,
        "交易单元（持仓市值 + 买入资金预占）占单元总资产比例（比例口径，0.5 表示 50%）；缺估值或总资产非正时不可计算",
        keywords=("在途仓位", "总仓位"),
    ),
    StaticFieldSpec(
        "unit",
        "effective_total_position_pct",
        "生效总仓位上限",
        "unit",
        "percent",
        "生效总仓位上限",
        False,
        "交易单元当前合成后的生效总仓位上限（比例口径，0.8 表示 80%）",
        keywords=("仓位上限", "总仓位"),
    ),
    StaticFieldSpec(
        "unit",
        "incrementable_budget",
        "可增持预算",
        "unit",
        "yuan",
        "可增持预算",
        False,
        "按生效总仓位上限计算的可增持金额（元）；上限为 100% 时恒等于可用资金，低于 100% 且缺估值时不可计算",
        keywords=("预算", "可买金额"),
    ),
    StaticFieldSpec(
        "unit",
        "overweight_pct",
        "超仓比例",
        "unit",
        "percent",
        "超仓比例",
        False,
        "max(0, 当前总仓位 - 生效总仓位上限)（比例口径）；当前总仓位不可计算时不可计算",
        keywords=("超仓", "总仓位"),
    ),
    StaticFieldSpec(
        "unit",
        "today_pnl_pct",
        "单元当日盈亏比例",
        "unit",
        "percent",
        "单元当日盈亏比例",
        False,
        "当日盈亏 ÷ 期初单元总资产（比例口径，-0.03 表示亏损 3%）；虚拟单元限定当前周期并排除资金调整，基准非正或缺估值时不可计算",
        keywords=("当日盈亏", "日内亏损", "盈亏比例"),
    ),
    StaticFieldSpec(
        "unit",
        "current_drawdown_pct",
        "单元当前回撤",
        "unit",
        "percent",
        "单元当前回撤",
        False,
        "相对历史净值高点的回撤比例（比例口径，0.08 表示回撤 8%）；虚拟单元限定当前周期并排除资金调整，基准非正或缺估值时不可计算",
        keywords=("回撤", "最大回撤"),
    ),
)

POSITION_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec("position", "shares", "持仓股数", "position", "shares", "持仓股数", False, "当前持仓总股数（股）"),
    StaticFieldSpec(
        "position",
        "sellable_shares",
        "可卖股数",
        "position",
        "shares",
        "可卖股数",
        False,
        "扣除预占后的当前可卖股数（股）",
    ),
    StaticFieldSpec(
        "position", "cost_price", "持仓成本价", "position", "yuan", "持仓成本价", False, "剩余份额含费成本价（元/股）"
    ),
    StaticFieldSpec(
        "position",
        "position_pct",
        "持仓占比",
        "position",
        "percent",
        "持仓占比",
        False,
        "该证券持仓市值占单元总资产比例（比例口径，0.2 表示 20%）",
    ),
    StaticFieldSpec(
        "position",
        "return_pct",
        "持仓收益率",
        "position",
        "percent",
        "持仓收益率",
        False,
        "相对含费成本收益率（比例口径，0.05 表示 5%）",
    ),
    StaticFieldSpec(
        "position",
        "held_days",
        "持有交易日数",
        "position",
        "days",
        "持有交易日数",
        False,
        "按最早剩余批次计算的交易日数",
    ),
    StaticFieldSpec(
        "position",
        "day_start_shares",
        "日初持仓股数",
        "position",
        "shares",
        "日初持仓股数",
        False,
        "该单元该证券当日交易开始前的持仓股数，盘中重开保持",
    ),
    StaticFieldSpec(
        "position",
        "holding_high",
        "买入以来最高价",
        "position",
        "yuan",
        "买入以来最高价",
        False,
        "持仓期间不复权最高价（元）",
    ),
)

TRADE_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "trade",
        "today_buy_shares",
        "今日买入股数",
        "trade",
        "shares",
        "今日买入股数",
        False,
        "该单元该证券今日已成交买入总股数",
    ),
    StaticFieldSpec(
        "trade",
        "today_buy_amount",
        "今日买入金额",
        "trade",
        "yuan",
        "今日买入金额",
        False,
        "该单元该证券今日已成交买入总金额（元）",
    ),
    StaticFieldSpec(
        "trade",
        "today_buy_count",
        "今日买入次数",
        "trade",
        "number",
        "今日买入次数",
        False,
        "该单元该证券今日有成交的独立买单张数（分笔计 1，无成交撤单计 0）",
    ),
    StaticFieldSpec(
        "trade",
        "today_sell_shares",
        "今日卖出股数",
        "trade",
        "shares",
        "今日卖出股数",
        False,
        "该单元该证券今日已成交卖出总股数",
    ),
    StaticFieldSpec(
        "trade",
        "today_sell_amount",
        "今日卖出金额",
        "trade",
        "yuan",
        "今日卖出金额",
        False,
        "该单元该证券今日已成交卖出总金额（元）",
    ),
    StaticFieldSpec(
        "trade",
        "today_sell_count",
        "今日卖出次数",
        "trade",
        "number",
        "今日卖出次数",
        False,
        "该单元该证券今日有成交的独立卖单张数（分笔计 1，无成交撤单计 0）",
    ),
    StaticFieldSpec(
        "trade",
        "last_fill_price",
        "最近成交价",
        "trade",
        "yuan",
        "最近成交价",
        False,
        "该单元该证券最近一笔成交均价（元/股）；无成交时不可计算",
    ),
    StaticFieldSpec(
        "trade",
        "last_fill_elapsed_seconds",
        "距最近成交秒数",
        "trade",
        "seconds",
        "距最近成交秒数",
        False,
        "当前时刻距最近一笔成交经过的秒数；无成交时不可计算",
    ),
    StaticFieldSpec(
        "trade",
        "last_buy_price",
        "最近买入价",
        "trade",
        "yuan",
        "最近买入价",
        False,
        "该单元该证券最近一笔买入成交均价（元/股）；无买入成交时不可计算",
    ),
    StaticFieldSpec(
        "trade",
        "last_buy_elapsed_seconds",
        "距最近买入秒数",
        "trade",
        "seconds",
        "距最近买入秒数",
        False,
        "当前时刻距最近一笔买入成交经过的秒数；无买入成交时不可计算",
    ),
    StaticFieldSpec(
        "trade",
        "last_sell_price",
        "最近卖出价",
        "trade",
        "yuan",
        "最近卖出价",
        False,
        "该单元该证券最近一笔卖出成交均价（元/股）；无卖出成交时不可计算",
    ),
    StaticFieldSpec(
        "trade",
        "last_sell_elapsed_seconds",
        "距最近卖出秒数",
        "trade",
        "seconds",
        "距最近卖出秒数",
        False,
        "当前时刻距最近一笔卖出成交经过的秒数；无卖出成交时不可计算",
    ),
)

OPEN_ORDER_SUMMARY_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "open_order",
        "inflight_buy_shares",
        "在途买入股数",
        "open_order",
        "shares",
        "在途买入股数",
        False,
        "该单元该证券当前未终结买单的未成交余量（股）",
    ),
    StaticFieldSpec(
        "open_order",
        "inflight_sell_shares",
        "在途卖出股数",
        "open_order",
        "shares",
        "在途卖出股数",
        False,
        "该单元该证券当前未终结卖单的未成交余量（股）",
    ),
)

OPEN_ORDER_DETAIL_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "open_order",
        "order_price",
        "委托限价",
        "open_order",
        "yuan",
        "委托限价",
        False,
        "当前未终结委托限价（元/股）；无在途委托时不可计算",
    ),
    StaticFieldSpec(
        "open_order",
        "order_shares",
        "委托申报股数",
        "open_order",
        "shares",
        "委托申报股数",
        False,
        "当前未终结委托申报股数；无在途委托时不可计算",
    ),
    StaticFieldSpec(
        "open_order",
        "filled_shares",
        "委托已成交股数",
        "open_order",
        "shares",
        "委托已成交股数",
        False,
        "当前未终结委托已成交股数；无在途委托时不可计算",
    ),
    StaticFieldSpec(
        "open_order",
        "wait_seconds",
        "委托等待秒数",
        "open_order",
        "seconds",
        "委托等待秒数",
        False,
        "当前未终结委托自提交以来的等待秒数；无在途委托时不可计算",
    ),
)

OPEN_ORDER_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    *OPEN_ORDER_SUMMARY_FIELD_SPECS,
    *OPEN_ORDER_DETAIL_FIELD_SPECS,
)

SORT_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "sort", "rank", "排序名次", "sort", "number", "排序名次", False, "上游排序产生的稳定名次（从 1 开始）"
    ),
    StaticFieldSpec("sort", "score", "排序得分", "sort", "number", "排序得分", False, "上游单项或加权排序产生的得分"),
)

ORDER_EVENT_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec("event", "fill_price", "本笔成交价", "event", "yuan", "本笔成交价", False, "本笔成交价格（元/股）"),
    StaticFieldSpec(
        "event", "fill_shares", "本笔成交股数", "event", "shares", "本笔成交股数", False, "本笔成交股数（股）"
    ),
    StaticFieldSpec(
        "event",
        "cumulative_filled_shares",
        "累计成交股数",
        "event",
        "shares",
        "累计成交股数",
        False,
        "原单累计成交股数（股）",
    ),
    StaticFieldSpec(
        "event",
        "cumulative_filled_amount",
        "累计成交金额",
        "event",
        "yuan",
        "累计成交金额",
        False,
        "原单累计成交金额（元）",
    ),
)

UNIT_RISK_EVENT_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "event",
        "previous_trading_mode",
        "原交易模式",
        "event",
        "number",
        "原交易模式",
        False,
        "变化前生效交易模式严格度编码（0 允许买卖、1 只减不增、2 暂停委托）",
        keywords=("交易模式", "风控事件"),
    ),
    StaticFieldSpec(
        "event",
        "new_trading_mode",
        "新交易模式",
        "event",
        "number",
        "新交易模式",
        False,
        "变化后生效交易模式严格度编码（0 允许买卖、1 只减不增、2 暂停委托）",
        keywords=("交易模式", "风控事件"),
    ),
    StaticFieldSpec(
        "event",
        "previous_total_position_pct",
        "原总仓位上限",
        "event",
        "percent",
        "原总仓位上限",
        False,
        "变化前生效总仓位上限（0..1 比例口径，0.8 表示 80%）",
        keywords=("仓位上限", "风控事件"),
    ),
    StaticFieldSpec(
        "event",
        "new_total_position_pct",
        "新总仓位上限",
        "event",
        "percent",
        "新总仓位上限",
        False,
        "变化后生效总仓位上限（0..1 比例口径，0.5 表示 50%）",
        keywords=("仓位上限", "风控事件"),
    ),
    StaticFieldSpec(
        "event",
        "current_total_position_pct",
        "事件当前总仓位",
        "event",
        "percent",
        "事件当前总仓位",
        False,
        "触发时目标单元当前总仓位（持仓市值 / 总资产，0..1 比例口径）；缺估值时不可计算",
        keywords=("当前总仓位", "总仓位", "风控事件"),
    ),
    StaticFieldSpec(
        "event",
        "overweight_pct",
        "事件超仓比例",
        "event",
        "percent",
        "事件超仓比例",
        False,
        "触发时超仓比例（max(0, 当前总仓位 - 新上限)，0..1 比例口径）；缺估值时不可计算",
        keywords=("超仓比例", "超仓", "风控事件"),
    ),
    StaticFieldSpec(
        "event",
        "overweight_amount",
        "超仓金额",
        "event",
        "yuan",
        "超仓金额",
        False,
        "触发时超仓金额（max(0, 持仓市值 - 总资产 * 新上限)，元）；缺估值时不可计算",
        keywords=("超仓金额", "超仓", "风控事件"),
    ),
)

EVENT_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    *ORDER_EVENT_FIELD_SPECS,
    *UNIT_RISK_EVENT_FIELD_SPECS,
)

MARKET_BREADTH_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "market_breadth",
        "up_count",
        "全市场上涨家数",
        "market_breadth",
        "number",
        "全市场上涨家数",
        False,
        "全市场上涨家数；缺失时不可计算，不补零",
        keywords=("上涨家数", "广度", "涨跌"),
    ),
    StaticFieldSpec(
        "market_breadth",
        "down_count",
        "全市场下跌家数",
        "market_breadth",
        "number",
        "全市场下跌家数",
        False,
        "全市场下跌家数；缺失时不可计算，不补零",
        keywords=("下跌家数", "广度", "涨跌"),
    ),
    StaticFieldSpec(
        "market_breadth",
        "flat_count",
        "全市场平盘家数",
        "market_breadth",
        "number",
        "全市场平盘家数",
        False,
        "全市场平盘家数；缺失时不可计算，不补零",
        keywords=("平盘家数", "广度", "涨跌"),
    ),
    StaticFieldSpec(
        "market_breadth",
        "up_ratio",
        "全市场上涨占比",
        "market_breadth",
        "percent",
        "全市场上涨占比",
        False,
        "全市场上涨占比（0..1 比例口径，如 0.6 表示 60%）；缺失时不可计算，不补零",
        keywords=("上涨占比", "广度", "涨跌"),
    ),
    StaticFieldSpec(
        "market_breadth",
        "limit_up_count",
        "全市场涨停家数",
        "market_breadth",
        "number",
        "全市场涨停家数",
        False,
        "全市场涨停家数；缺失时不可计算，不补零",
        keywords=("涨停家数", "涨停", "广度"),
    ),
    StaticFieldSpec(
        "market_breadth",
        "limit_down_count",
        "全市场跌停家数",
        "market_breadth",
        "number",
        "全市场跌停家数",
        False,
        "全市场跌停家数；缺失时不可计算，不补零",
        keywords=("跌停家数", "跌停", "广度"),
    ),
    StaticFieldSpec(
        "market_breadth",
        "broken_limit_count",
        "全市场炸板家数",
        "market_breadth",
        "number",
        "全市场炸板家数",
        False,
        "全市场炸板家数；缺失时不可计算，不补零",
        keywords=("炸板家数", "炸板", "广度"),
    ),
    StaticFieldSpec(
        "market_breadth",
        "seal_rate",
        "全市场封板率",
        "market_breadth",
        "percent",
        "全市场封板率",
        False,
        "全市场封板率（0..1 比例口径，如 0.75 表示 75%）；缺失时不可计算，不补零",
        keywords=("封板率", "封板", "广度"),
    ),
    StaticFieldSpec(
        "market_breadth",
        "highest_board",
        "全市场最高连板数",
        "market_breadth",
        "number",
        "全市场最高连板数",
        False,
        "全市场最高连板数；缺失时不可计算，不补零",
        keywords=("最高连板", "连板", "广度"),
    ),
    StaticFieldSpec(
        "market_breadth",
        "total_amount",
        "全市场成交额",
        "market_breadth",
        "yuan",
        "全市场成交额",
        False,
        "全市场累计成交额（元）；缺失时不可计算，不补零",
        keywords=("市场成交额", "成交额", "广度"),
    ),
)

MARKET_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in MARKET_FIELD_SPECS}
MARKET_BREADTH_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in MARKET_BREADTH_FIELD_SPECS}
SOURCE_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in SOURCE_FIELD_SPECS}
WATCHLIST_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in WATCHLIST_FIELD_SPECS}
UNIT_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in UNIT_FIELD_SPECS}
POSITION_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in POSITION_FIELD_SPECS}
TRADE_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in TRADE_FIELD_SPECS}
OPEN_ORDER_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in OPEN_ORDER_FIELD_SPECS}
SORT_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in SORT_FIELD_SPECS}
ORDER_EVENT_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in ORDER_EVENT_FIELD_SPECS}
UNIT_RISK_EVENT_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in UNIT_RISK_EVENT_FIELD_SPECS}
EVENT_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in EVENT_FIELD_SPECS}
_LANGUAGE_POSITION_TOKENS = frozenset(POSITION)
POSITION_EXPRESSION_TOKENS: frozenset[str] = frozenset(
    spec.expression_token for spec in POSITION_FIELD_SPECS if spec.expression_token not in _LANGUAGE_POSITION_TOKENS
)
BUILTIN_EXPRESSION_FIELD_MAP: dict[str, tuple[FieldNamespace, str]] = {
    **{spec.expression_token: (spec.namespace, spec.field) for spec in SOURCE_FIELD_SPECS},
    **{spec.expression_token: (spec.namespace, spec.field) for spec in WATCHLIST_FIELD_SPECS},
    **{spec.expression_token: (spec.namespace, spec.field) for spec in SORT_FIELD_SPECS},
    **{spec.expression_token: (spec.namespace, spec.field) for spec in UNIT_FIELD_SPECS},
    **{
        spec.expression_token: (spec.namespace, spec.field)
        for spec in POSITION_FIELD_SPECS
        if spec.expression_token not in _LANGUAGE_POSITION_TOKENS
    },
    **{spec.expression_token: (spec.namespace, spec.field) for spec in TRADE_FIELD_SPECS},
    **{spec.expression_token: (spec.namespace, spec.field) for spec in OPEN_ORDER_FIELD_SPECS},
    **{spec.expression_token: (spec.namespace, spec.field) for spec in EVENT_FIELD_SPECS},
}


def builtin_expression_tokens(
    *,
    has_strategy_hit_count: bool = False,
    has_watchlist: bool = False,
    has_order_event: bool = False,
    has_unit_risk_event: bool = False,
    ranked: bool = False,
    scored: bool = False,
    has_unit_scope: bool = False,
) -> set[str]:
    """
    按当前节点上游能力从静态字段表推导可用内联表达式内置变量名，避免在校验器中硬编码中文字段名。
    """
    tokens: set[str] = set()
    if has_strategy_hit_count:
        tokens.update(spec.expression_token for spec in SOURCE_FIELD_SPECS)
    if has_watchlist:
        tokens.update(spec.expression_token for spec in WATCHLIST_FIELD_SPECS)
    if has_order_event:
        tokens.update(spec.expression_token for spec in ORDER_EVENT_FIELD_SPECS)
    if has_unit_risk_event:
        tokens.update(spec.expression_token for spec in UNIT_RISK_EVENT_FIELD_SPECS)
    if ranked:
        tokens.add(SORT_FIELDS_BY_NAME["rank"].expression_token)
    if scored:
        tokens.add(SORT_FIELDS_BY_NAME["score"].expression_token)
    if has_unit_scope:
        for token, (ns, _field) in BUILTIN_EXPRESSION_FIELD_MAP.items():
            if ns in UNIT_SCOPED_NAMESPACES:
                tokens.add(token)
    return tokens


def _serialize_static_specs(specs: tuple[StaticFieldSpec, ...]) -> list[dict[str, Any]]:
    return [
        {
            "namespace": spec.namespace,
            "field": spec.field,
            "label": spec.label,
            "category": spec.category,
            "unit": spec.unit,
            "expression_token": spec.expression_token,
            "supports_security_override": spec.supports_security_override,
            "description": spec.description,
            "keywords": list(spec.keywords),
        }
        for spec in specs
    ]


def static_field_catalog() -> dict[str, list[dict[str, Any]]]:
    """
    按分组导出全部静态业务字段元数据，供前端离线推导与展示标签复用，避免前后端手写多份字段表。
    """
    return {
        "market": _serialize_static_specs(MARKET_FIELD_SPECS),
        "market_breadth": _serialize_static_specs(MARKET_BREADTH_FIELD_SPECS),
        "source": _serialize_static_specs(SOURCE_FIELD_SPECS),
        "watchlist": _serialize_static_specs(WATCHLIST_FIELD_SPECS),
        "unit": _serialize_static_specs(UNIT_FIELD_SPECS),
        "position": _serialize_static_specs(POSITION_FIELD_SPECS),
        "trade": _serialize_static_specs(TRADE_FIELD_SPECS),
        "open_order_summary": _serialize_static_specs(OPEN_ORDER_SUMMARY_FIELD_SPECS),
        "open_order_detail": _serialize_static_specs(OPEN_ORDER_DETAIL_FIELD_SPECS),
        "sort": _serialize_static_specs(SORT_FIELD_SPECS),
        "event": _serialize_static_specs(EVENT_FIELD_SPECS),
    }


def is_scalar_value_spec(
    spec: ValueSpec,
    scalar_names: AbstractSet[str] = frozenset(),
    *,
    known_global_uses: AbstractSet[str] = frozenset(),
) -> bool:
    """
    判断值来源是否与单只证券无关、可作为全局控制流标量通过启动连线向下游传递。
    """
    if isinstance(spec, ConstantValue):
        return True
    if isinstance(spec, SetStatValue):
        return spec.stat != "share_of_sum"
    if isinstance(spec, FieldRefValue):
        if spec.namespace == "market_breadth":
            return True
        if spec.namespace == "market":
            return spec.security is not None
        if spec.namespace == "unit":
            return spec.unit_scope == "fixed" and bool(spec.unit_id and spec.unit_id.strip())
        if spec.namespace == "computed":
            return spec.field in scalar_names
        return spec.namespace == "event"
    if isinstance(spec, FormulaOutputValue):
        return spec.use.security is not None or dump(spec.use) in known_global_uses
    if isinstance(spec, ExpressionValue):
        if spec.security is not None:
            return True
        if not spec.text.strip():
            return False
        try:
            sel = compile_expression(
                spec.text,
                spec.input_spec or DEFAULT_EXPRESSION_INPUT_SPEC,
                external_variables=scalar_names,
            )
        except Rejected:
            return False
        if expression_uses_stock_data(sel):
            return False
        return bool(sel.deps.breadth_fields or sel.deps.constant_only or sel.deps.variable_fields) and set(
            sel.deps.variable_fields
        ).issubset(scalar_names)
    return False


def compute_node_emitted_fields(node: Node, *, limit: int | None = None) -> tuple[ComputedFieldMeta, ...]:
    """
    列出单个计算节点按配置顺序导出的命名字段元数据；limit 可截断到第 limit 项之前（供顺序引用）。
    """
    cfg = node.config
    if not isinstance(cfg, ComputeNode):
        return ()
    display_name = node.name.strip() or f"计算 {node.node_id[:6]}"
    items = cfg.fields if limit is None else cfg.fields[:limit]
    emitted: list[ComputedFieldMeta] = []
    scalar_names: set[str] = set()
    for item in items:
        if isinstance(item, ComputedField):
            if item.name.strip():
                clean = item.name.strip()
                scalar = cfg.flow_mode == "control" or is_scalar_value_spec(item.value, scalar_names)
                if scalar:
                    scalar_names.add(clean)
                emitted.append(ComputedFieldMeta(node.node_id, display_name, clean, item.unit, is_scalar=scalar))
        elif isinstance(item, ComputedFormulaOutputs):
            scalar = cfg.flow_mode == "control" or item.use.security is not None
            for out_name in item.use.outputs:
                target_name = item.aliases.get(out_name, out_name).strip()
                if target_name:
                    if scalar:
                        scalar_names.add(target_name)
                    emitted.append(
                        ComputedFieldMeta(node.node_id, display_name, target_name, "number", is_scalar=scalar)
                    )
    return tuple(emitted)


def deduplicate_computed_meta(items: tuple[ComputedFieldMeta, ...]) -> tuple[ComputedFieldMeta, ...]:
    """
    按 (source_node_id, name) 对上游计算字段元数据去重，同时保留异源同名项以便后续消歧。
    """
    seen: dict[tuple[str, str], ComputedFieldMeta] = {}
    for meta in items:
        seen.setdefault((meta.source_node_id, meta.name), meta)
    return tuple(seen.values())


@dataclass(frozen=True)
class GraphCapabilities:
    """
    单个节点或端口携带的统一上游能力快照，供图校验与可用字段目录共享同一传播规则。
    """

    has_source: bool = False
    has_units: bool = False
    has_open_orders: bool = False
    has_watchlist: bool = False
    watchlist_ids: tuple[str, ...] = ()
    ranked: bool = False
    scored: bool = False
    has_order_event: bool = False
    has_unit_risk_event: bool = False
    computed_fields: tuple[ComputedFieldMeta, ...] = ()
    holding_unit_ids: frozenset[str] = frozenset()
    source_strategies: frozenset[str] = frozenset()


def merge_upstream_capabilities(
    items: tuple[GraphCapabilities, ...],
    *,
    preserve_order_stats: bool = True,
) -> GraphCapabilities:
    """
    合并多路或单路数据上游的能力快照；集合运算清空排序依据，其余属性取并集。
    """
    if not items:
        return GraphCapabilities()
    wl_ids: list[str] = []
    computed: list[ComputedFieldMeta] = []
    for item in items:
        for wid in item.watchlist_ids:
            if wid not in wl_ids:
                wl_ids.append(wid)
        computed.extend(item.computed_fields)
    source_strategies = frozenset().union(*(item.source_strategies for item in items))
    return GraphCapabilities(
        has_source=bool(source_strategies) or any(item.has_source for item in items),
        has_units=any(item.has_units for item in items),
        has_open_orders=any(item.has_open_orders for item in items),
        has_watchlist=any(item.has_watchlist for item in items),
        watchlist_ids=tuple(wl_ids),
        ranked=preserve_order_stats and any(item.ranked for item in items),
        scored=preserve_order_stats and any(item.scored for item in items),
        has_order_event=any(item.has_order_event for item in items),
        has_unit_risk_event=any(item.has_unit_risk_event for item in items),
        computed_fields=deduplicate_computed_meta(tuple(computed)),
        holding_unit_ids=frozenset().union(*(item.holding_unit_ids for item in items)),
        source_strategies=source_strategies,
    )


def node_output_capabilities(
    node: Node,
    upstream: GraphCapabilities,
    *,
    computed_override: tuple[ComputedFieldMeta, ...] | None = None,
) -> GraphCapabilities:
    """
    依据节点配置与已汇总上游能力推导本节点输出端口携带的能力，作为图分析与字段收集的单一事实来源。
    """
    cfg = node.config
    if isinstance(cfg, TriggerNode):
        if isinstance(cfg.schedule, WatchlistEventSchedule):
            wids = (cfg.schedule.watchlist_id,) if cfg.schedule.watchlist_id.strip() else ()
            return GraphCapabilities(has_watchlist=True, watchlist_ids=wids)
        if isinstance(cfg.schedule, OrderEventSchedule):
            uids = frozenset(u for u in cfg.schedule.unit_ids if u.strip())
            return GraphCapabilities(has_units=True, has_order_event=True, holding_unit_ids=uids)
        if isinstance(cfg.schedule, UnitRiskEventSchedule):
            uids = frozenset(u for u in cfg.schedule.unit_ids if u.strip())
            return GraphCapabilities(has_units=True, has_unit_risk_event=True, holding_unit_ids=uids)
        return GraphCapabilities()
    if isinstance(cfg, SourceNode):
        strategies = (
            frozenset({f"{cfg.plugin_id}/{cfg.strategy_id}"})
            if cfg.plugin_id.strip() and cfg.strategy_id.strip()
            else frozenset()
        )
        return GraphCapabilities(has_source=True, source_strategies=strategies)
    if isinstance(cfg, WatchlistNode):
        wids = (cfg.watchlist_id,) if cfg.watchlist_id.strip() else ()
        return GraphCapabilities(has_watchlist=True, watchlist_ids=wids)
    if isinstance(cfg, PositionsNode):
        uids = frozenset(u for u in cfg.unit_ids if u.strip())
        return GraphCapabilities(has_units=True, holding_unit_ids=uids)
    if isinstance(cfg, OpenOrdersNode):
        uids = frozenset(u for u in cfg.unit_ids if u.strip())
        return GraphCapabilities(has_units=True, has_open_orders=True, holding_unit_ids=uids)
    if isinstance(cfg, RouteNode):
        uids = frozenset(cfg.unit_ids) if cfg.unit_ids else upstream.holding_unit_ids
        return GraphCapabilities(
            has_source=upstream.has_source,
            has_units=upstream.has_units or bool(cfg.unit_ids),
            has_open_orders=upstream.has_open_orders,
            has_watchlist=upstream.has_watchlist,
            watchlist_ids=upstream.watchlist_ids,
            ranked=upstream.ranked,
            scored=upstream.scored,
            has_order_event=upstream.has_order_event,
            has_unit_risk_event=upstream.has_unit_risk_event,
            computed_fields=upstream.computed_fields,
            holding_unit_ids=uids,
            source_strategies=upstream.source_strategies,
        )
    if isinstance(cfg, SetNode):
        return GraphCapabilities(
            has_source=upstream.has_source,
            has_units=upstream.has_units,
            has_open_orders=upstream.has_open_orders,
            has_watchlist=upstream.has_watchlist,
            watchlist_ids=upstream.watchlist_ids,
            ranked=False,
            scored=False,
            has_order_event=upstream.has_order_event,
            has_unit_risk_event=upstream.has_unit_risk_event,
            computed_fields=upstream.computed_fields,
            holding_unit_ids=upstream.holding_unit_ids,
            source_strategies=upstream.source_strategies,
        )
    if isinstance(cfg, SortNode):
        return GraphCapabilities(
            has_source=upstream.has_source,
            has_units=upstream.has_units,
            has_open_orders=upstream.has_open_orders,
            has_watchlist=upstream.has_watchlist,
            watchlist_ids=upstream.watchlist_ids,
            ranked=True,
            scored=cfg.method != "lexicographic",
            has_order_event=upstream.has_order_event,
            has_unit_risk_event=upstream.has_unit_risk_event,
            computed_fields=upstream.computed_fields,
            holding_unit_ids=upstream.holding_unit_ids,
            source_strategies=upstream.source_strategies,
        )
    if isinstance(cfg, ComputeNode):
        emitted = (
            computed_override
            if computed_override is not None
            else deduplicate_computed_meta((*upstream.computed_fields, *compute_node_emitted_fields(node)))
        )
        return GraphCapabilities(
            has_source=upstream.has_source,
            has_units=upstream.has_units,
            has_open_orders=upstream.has_open_orders,
            has_watchlist=upstream.has_watchlist,
            watchlist_ids=upstream.watchlist_ids,
            ranked=upstream.ranked,
            scored=upstream.scored,
            has_order_event=upstream.has_order_event,
            has_unit_risk_event=upstream.has_unit_risk_event,
            computed_fields=emitted,
            holding_unit_ids=upstream.holding_unit_ids,
            source_strategies=upstream.source_strategies,
        )
    return upstream


def collect_available_fields(
    graph: Graph,
    node_id: str,
    *,
    port_id: str | None = None,
    query: str = "",
    field_index: int | None = None,
    watchlist_snapshot_fields: Mapping[str, tuple[WatchlistFieldMeta, ...]] | None = None,
) -> tuple[AvailableFieldInfo, ...]:
    """
    面向草稿图的宽容上游字段收集：即使整图尚未搭建完成，仍按可达上游返回可搜索字段并在同名异源时标注来源。
    """
    nodes = {node.node_id: node for node in graph.nodes}
    target = nodes.get(node_id)
    if target is None:
        return ()

    incoming: dict[str, list[tuple[str, str]]] = {nid: [] for nid in nodes}
    start_incoming: dict[str, list[Edge]] = {nid: [] for nid in nodes}
    for edge in graph.edges:
        if edge.source_node_id in nodes and edge.target_node_id in nodes:
            if edge.kind == "start":
                start_incoming[edge.target_node_id].append(edge)
                continue
            incoming[edge.target_node_id].append((edge.source_node_id, edge.target_port_id))

    memo: dict[str, GraphCapabilities] = {}
    start_memo: dict[str, GraphCapabilities] = {}
    visiting: set[str] = set()
    start_visiting: set[str] = set()

    def start_caps(nid: str) -> GraphCapabilities:
        if nid in start_memo:
            return start_memo[nid]
        if nid in start_visiting:
            return GraphCapabilities()
        start_visiting.add(nid)
        gathered: list[GraphCapabilities] = []
        for edge in start_incoming.get(nid, ()):
            src = nodes[edge.source_node_id]
            if isinstance(src.config, TriggerNode):
                gathered.append(
                    GraphCapabilities(
                        has_order_event=isinstance(src.config.schedule, OrderEventSchedule),
                        has_unit_risk_event=isinstance(src.config.schedule, UnitRiskEventSchedule),
                    )
                )
            elif isinstance(src.config, ComputeNode):
                base = start_caps(src.node_id) if src.config.flow_mode == "control" else upstream_caps(src.node_id)
                emitted = deduplicate_computed_meta(
                    tuple(m for m in (*base.computed_fields, *compute_node_emitted_fields(src)) if m.is_scalar)
                )
                gathered.append(
                    GraphCapabilities(
                        has_order_event=base.has_order_event,
                        has_unit_risk_event=base.has_unit_risk_event,
                        computed_fields=emitted,
                    )
                )
            elif isinstance(src.config, RouteNode) and src.config.flow_mode == "control":
                gathered.append(start_caps(src.node_id))
            else:
                gathered.append(start_caps(src.node_id))
        start_visiting.remove(nid)
        result = merge_upstream_capabilities(tuple(gathered))
        start_memo[nid] = result
        return result

    def upstream_caps(nid: str, *, only_port: str | None = None) -> GraphCapabilities:
        if only_port is None and nid in memo:
            return memo[nid]
        if nid in visiting:
            return GraphCapabilities()
        visiting.add(nid)
        target_node = nodes[nid]
        edges_in = incoming.get(nid, [])
        if only_port is not None:
            edges_in = [(src, tp) for src, tp in edges_in if tp == only_port]
        elif isinstance(target_node.config, SetNode) and target_node.config.operation == "difference":
            edges_in = [(src, tp) for src, tp in edges_in if tp == "minuend"]
        src_caps = tuple(node_output_capabilities(nodes[src_id], upstream_caps(src_id)) for src_id, _ in edges_in)
        visiting.remove(nid)
        merged = merge_upstream_capabilities(src_caps)
        if not edges_in and isinstance(
            target_node.config, (SourceNode, WatchlistNode, PositionsNode, OpenOrdersNode, SecuritiesNode)
        ):
            sc = start_caps(nid)
            if sc.computed_fields or sc.has_order_event or sc.has_unit_risk_event:
                merged = GraphCapabilities(
                    has_source=merged.has_source,
                    has_units=merged.has_units,
                    has_open_orders=merged.has_open_orders,
                    has_watchlist=merged.has_watchlist,
                    watchlist_ids=merged.watchlist_ids,
                    ranked=merged.ranked,
                    scored=merged.scored,
                    has_order_event=merged.has_order_event or sc.has_order_event,
                    has_unit_risk_event=merged.has_unit_risk_event or sc.has_unit_risk_event,
                    computed_fields=deduplicate_computed_meta((*sc.computed_fields, *merged.computed_fields)),
                    holding_unit_ids=merged.holding_unit_ids,
                    source_strategies=merged.source_strategies,
                )
        if only_port is None:
            memo[nid] = merged
        return merged

    is_control = (
        isinstance(target.config, (ComputeNode, RouteNode)) and target.config.flow_mode == "control"
    ) or isinstance(target.config, UnitRiskNode)
    caps = start_caps(node_id) if is_control else upstream_caps(node_id, only_port=port_id)
    if not is_control and port_id is None:
        sc = start_caps(node_id)
        if sc.computed_fields or sc.has_order_event or sc.has_unit_risk_event:
            caps = GraphCapabilities(
                has_source=caps.has_source,
                has_units=caps.has_units,
                has_open_orders=caps.has_open_orders,
                has_watchlist=caps.has_watchlist,
                watchlist_ids=caps.watchlist_ids,
                ranked=caps.ranked,
                scored=caps.scored,
                has_order_event=caps.has_order_event or sc.has_order_event,
                has_unit_risk_event=caps.has_unit_risk_event or sc.has_unit_risk_event,
                computed_fields=deduplicate_computed_meta((*sc.computed_fields, *caps.computed_fields)),
                holding_unit_ids=caps.holding_unit_ids,
                source_strategies=caps.source_strategies,
            )
    has_source = caps.has_source
    has_units = caps.has_units
    has_open_orders = caps.has_open_orders
    has_watchlist = caps.has_watchlist
    wl_ids = caps.watchlist_ids
    ranked = caps.ranked
    scored = caps.scored
    has_order_event = caps.has_order_event
    has_unit_risk_event = caps.has_unit_risk_event
    upstream_computed = caps.computed_fields
    if (
        isinstance(target.config, RouteNode)
        and target.config.unit_ids
        or isinstance(target.config, (TradeNode, CancelNode))
        and target.config.unit_scope == "fixed"
        and target.config.unit_ids
    ):
        has_units = True
    local_computed: tuple[ComputedFieldMeta, ...] = ()
    if isinstance(target.config, ComputeNode) and field_index is not None:
        local_computed = compute_node_emitted_fields(target, limit=field_index)

    all_computed = deduplicate_computed_meta((*upstream_computed, *local_computed))
    name_counts = Counter(meta.name for meta in all_computed)

    def _static_info(spec: StaticFieldSpec) -> AvailableFieldInfo:
        return AvailableFieldInfo(
            namespace=spec.namespace,
            field=spec.field,
            label=spec.label,
            display_label=spec.label,
            category=spec.category,
            unit=spec.unit,
            expression_token=spec.expression_token,
            supports_security_override=spec.supports_security_override,
            description=spec.description,
        )

    keyword_index: dict[tuple[FieldNamespace, str], tuple[str, ...]] = {
        (spec.namespace, spec.field): spec.keywords
        for spec in (
            *MARKET_FIELD_SPECS,
            *MARKET_BREADTH_FIELD_SPECS,
            *SOURCE_FIELD_SPECS,
            *WATCHLIST_FIELD_SPECS,
            *UNIT_FIELD_SPECS,
            *POSITION_FIELD_SPECS,
            *TRADE_FIELD_SPECS,
            *OPEN_ORDER_FIELD_SPECS,
            *SORT_FIELD_SPECS,
            *EVENT_FIELD_SPECS,
        )
    }

    fields: list[AvailableFieldInfo] = [_static_info(spec) for spec in MARKET_FIELD_SPECS]
    fields.extend(_static_info(spec) for spec in MARKET_BREADTH_FIELD_SPECS)
    if is_control:
        fields.extend(_static_info(spec) for spec in UNIT_FIELD_SPECS)
    else:
        if has_source:
            fields.extend(_static_info(spec) for spec in SOURCE_FIELD_SPECS)
        if has_watchlist:
            fields.extend(_static_info(spec) for spec in WATCHLIST_FIELD_SPECS)
            if watchlist_snapshot_fields:
                seen_wl_fields: set[str] = set()
                for wid in wl_ids:
                    for wf in watchlist_snapshot_fields.get(wid, ()):
                        if wf.name in seen_wl_fields:
                            continue
                        seen_wl_fields.add(wf.name)
                        fields.append(
                            AvailableFieldInfo(
                                namespace="watchlist_field",
                                field=wf.name,
                                label=wf.name,
                                display_label=wf.name,
                                category="watchlist",
                                unit=wf.unit,
                                expression_token=wf.name,
                                description=wf.description or f"入池快照命名字段「{wf.name}」",
                            )
                        )
        if has_units:
            fields.extend(_static_info(spec) for spec in UNIT_FIELD_SPECS)
            fields.extend(_static_info(spec) for spec in POSITION_FIELD_SPECS)
            fields.extend(_static_info(spec) for spec in TRADE_FIELD_SPECS)
            fields.extend(_static_info(spec) for spec in OPEN_ORDER_SUMMARY_FIELD_SPECS)
        if has_open_orders:
            fields.extend(_static_info(spec) for spec in OPEN_ORDER_DETAIL_FIELD_SPECS)
        if ranked:
            fields.extend(_static_info(spec) for spec in SORT_FIELD_SPECS if spec.field != "score" or scored)
    if has_order_event:
        fields.extend(_static_info(spec) for spec in ORDER_EVENT_FIELD_SPECS)
    if has_unit_risk_event:
        fields.extend(_static_info(spec) for spec in UNIT_RISK_EVENT_FIELD_SPECS)
    for meta in all_computed:
        collision = name_counts[meta.name] > 1
        source_label = meta.source_node_name if collision else None
        display = f"{meta.name}（{source_label}）" if collision and source_label else meta.name
        fields.append(
            AvailableFieldInfo(
                namespace="computed",
                field=meta.name,
                label=meta.name,
                display_label=display,
                category="computed",
                unit=meta.unit,
                expression_token=meta.name,
                source_node_id=meta.source_node_id,
                source_label=source_label,
                disambiguate_source=collision,
                description=f"来自计算节点「{meta.source_node_name}」的命名字段" if collision else "上游命名计算字段",
            )
        )

    needle = query.strip().lower()
    if needle:
        fields = [
            f
            for f in fields
            if needle in f.label.lower()
            or needle in f.display_label.lower()
            or needle in f.field.lower()
            or needle in f.expression_token.lower()
            or (f.source_label is not None and needle in f.source_label.lower())
            or needle in f.description.lower()
            or any(needle in kw.lower() for kw in keyword_index.get((f.namespace, f.field), ()))
        ]
    return tuple(fields)
