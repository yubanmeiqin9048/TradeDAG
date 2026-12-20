"""
工作流节点可用业务字段目录与草稿图上游字段静态推导（供节点校验、公式求值及字段搜索接口共用）。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from contracts.formulas import FieldNamespace, ValueUnit
from contracts.workflows import (
    ComputedField,
    ComputedFormulaOutputs,
    ComputeNode,
    Graph,
    Node,
    OrderEventSchedule,
    PositionsNode,
    RouteNode,
    SetNode,
    SortNode,
    SourceNode,
    TradeNode,
    TriggerNode,
    WatchlistEventSchedule,
    WatchlistNode,
)

type FieldCategory = Literal["market", "source", "watchlist", "position", "sort", "event", "computed"]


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
        "market", "last", "最新价", "market", "yuan", "最新价", True, "当前最新成交价（元）", quote_field="last"
    ),
    StaticFieldSpec(
        "market", "open", "开盘价", "market", "yuan", "开盘价", True, "当日开盘价（元）", quote_field="open"
    ),
    StaticFieldSpec(
        "market", "high", "最高价", "market", "yuan", "最高价", True, "当日最高价（元）", quote_field="high"
    ),
    StaticFieldSpec("market", "low", "最低价", "market", "yuan", "最低价", True, "当日最低价（元）", quote_field="low"),
    StaticFieldSpec(
        "market",
        "previous_close",
        "昨收价",
        "market",
        "yuan",
        "昨收价",
        True,
        "有效昨日收盘价（元）",
        quote_field="previous_close",
    ),
    StaticFieldSpec(
        "market",
        "change_pct",
        "涨跌幅",
        "market",
        "percent",
        "涨跌幅",
        True,
        "相对昨收涨跌幅（比例口径，0.05 表示 5%）",
        quote_field="change_pct",
    ),
    StaticFieldSpec(
        "market",
        "volume_shares",
        "成交量",
        "market",
        "shares",
        "成交股数",
        True,
        "当日累计成交股数（股）",
        quote_field="volume_shares",
    ),
    StaticFieldSpec(
        "market", "amount", "成交额", "market", "yuan", "成交额", True, "当日累计成交额（元）", quote_field="amount"
    ),
    StaticFieldSpec(
        "market",
        "upper_limit",
        "涨停价",
        "market",
        "yuan",
        "涨停价",
        True,
        "当日涨停价（元，指数不适用）",
        quote_field="upper_limit",
    ),
    StaticFieldSpec(
        "market",
        "lower_limit",
        "跌停价",
        "market",
        "yuan",
        "跌停价",
        True,
        "当日跌停价（元，指数不适用）",
        quote_field="lower_limit",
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
        "竞价成交额",
        True,
        "当日 09:25 集合竞价成交额（元）",
        quote_field="auction_amount",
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
        "流通股本",
        True,
        "当前流通股本（股）",
        fact_field="circulating_shares",
    ),
    StaticFieldSpec(
        "market",
        "total_shares",
        "总股本",
        "market",
        "shares",
        "总股本",
        True,
        "当前总股本（股）",
        fact_field="total_shares",
    ),
    StaticFieldSpec(
        "market",
        "listing_days",
        "上市自然日数",
        "market",
        "days",
        "上市自然日数",
        True,
        "按自然日计算的上市天数，上市当日为 0",
        fact_field="listing_date",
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
        "holding_high",
        "买入以来最高价",
        "position",
        "yuan",
        "买入以来最高价",
        False,
        "持仓期间不复权最高价（元）",
    ),
)

SORT_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec(
        "sort", "rank", "排序名次", "sort", "number", "排序名次", False, "上游排序产生的稳定名次（从 1 开始）"
    ),
    StaticFieldSpec("sort", "score", "排序得分", "sort", "number", "排序得分", False, "上游单项或加权排序产生的得分"),
)

EVENT_FIELD_SPECS: tuple[StaticFieldSpec, ...] = (
    StaticFieldSpec("event", "fill_price", "本笔成交价", "event", "yuan", "本笔成交价", False, "本笔成交价格（元/股）"),
    StaticFieldSpec(
        "event", "fill_shares", "本笔成交股数", "event", "shares", "本笔成交股数", False, "本笔成交股数（股）"
    ),
    StaticFieldSpec(
        "event", "fill_amount", "本笔成交金额", "event", "yuan", "本笔成交金额", False, "本笔成交金额（元）"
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
    StaticFieldSpec(
        "event",
        "average_fill_price",
        "成交均价",
        "event",
        "yuan",
        "成交均价",
        False,
        "原单累计成交均价（元/股）；零成交时不可计算",
    ),
)

MARKET_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in MARKET_FIELD_SPECS}
SOURCE_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in SOURCE_FIELD_SPECS}
WATCHLIST_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in WATCHLIST_FIELD_SPECS}
POSITION_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in POSITION_FIELD_SPECS}
SORT_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in SORT_FIELD_SPECS}
EVENT_FIELDS_BY_NAME: dict[str, StaticFieldSpec] = {spec.field: spec for spec in EVENT_FIELD_SPECS}
BUILTIN_EXPRESSION_FIELD_MAP: dict[str, tuple[FieldNamespace, str]] = {
    "来源策略命中数": ("source", "strategy_hit_count"),
    "入池价格": ("watchlist", "entry_price"),
    "入池名次": ("watchlist", "entry_rank"),
    "入池评分": ("watchlist", "entry_score"),
    "入池天数": ("watchlist", "days_in_watchlist"),
    "入池经过秒数": ("watchlist", "elapsed_seconds_in_watchlist"),
    "排序名次": ("sort", "rank"),
    "排序得分": ("sort", "score"),
    "持仓股数": ("position", "shares"),
    "可卖股数": ("position", "sellable_shares"),
    "本笔成交价": ("event", "fill_price"),
    "本笔成交股数": ("event", "fill_shares"),
    "本笔成交金额": ("event", "fill_amount"),
    "累计成交股数": ("event", "cumulative_filled_shares"),
    "累计成交金额": ("event", "cumulative_filled_amount"),
    "成交均价": ("event", "average_fill_price"),
}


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
    for item in items:
        if isinstance(item, ComputedField):
            if item.name.strip():
                emitted.append(ComputedFieldMeta(node.node_id, display_name, item.name.strip(), item.unit))
        elif isinstance(item, ComputedFormulaOutputs):
            for out_name in item.use.outputs:
                target_name = item.aliases.get(out_name, out_name).strip()
                if target_name:
                    emitted.append(ComputedFieldMeta(node.node_id, display_name, target_name, "number"))
    return tuple(emitted)


def deduplicate_computed_meta(items: tuple[ComputedFieldMeta, ...]) -> tuple[ComputedFieldMeta, ...]:
    """
    按 (source_node_id, name) 对上游计算字段元数据去重，同时保留异源同名项以便后续消歧。
    """
    seen: dict[tuple[str, str], ComputedFieldMeta] = {}
    for meta in items:
        seen.setdefault((meta.source_node_id, meta.name), meta)
    return tuple(seen.values())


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
    for edge in graph.edges:
        if edge.source_node_id in nodes and edge.target_node_id in nodes:
            if edge.source_port_id == "start" or edge.target_port_id == "start":
                continue
            incoming[edge.target_node_id].append((edge.source_node_id, edge.target_port_id))

    memo: dict[str, tuple[bool, bool, bool, tuple[str, ...], bool, bool, bool, tuple[ComputedFieldMeta, ...]]] = {}
    visiting: set[str] = set()

    def upstream_caps(
        nid: str, *, only_port: str | None = None
    ) -> tuple[bool, bool, bool, tuple[str, ...], bool, bool, bool, tuple[ComputedFieldMeta, ...]]:
        if only_port is None and nid in memo:
            return memo[nid]
        if nid in visiting:
            return False, False, False, (), False, False, False, ()
        visiting.add(nid)
        has_source = False
        has_holdings = False
        has_watchlist = False
        wl_ids: list[str] = []
        ranked = False
        scored = False
        has_order_event = False
        computed: list[ComputedFieldMeta] = []
        target_node = nodes[nid]
        edges_in = incoming.get(nid, [])
        if only_port is not None:
            edges_in = [(src, tp) for src, tp in edges_in if tp == only_port]
        elif isinstance(target_node.config, SetNode) and target_node.config.operation == "difference":
            edges_in = [(src, tp) for src, tp in edges_in if tp == "minuend"]
        for src_id, _ in edges_in:
            src_node = nodes[src_id]
            s_src, s_hold, s_wl, s_wl_ids, s_rank, s_score, s_oe, s_comp = node_output_caps(src_node)
            has_source = has_source or s_src
            has_holdings = has_holdings or s_hold
            has_watchlist = has_watchlist or s_wl
            for wid in s_wl_ids:
                if wid not in wl_ids:
                    wl_ids.append(wid)
            ranked = ranked or s_rank
            scored = scored or s_score
            has_order_event = has_order_event or s_oe
            computed.extend(s_comp)
        visiting.remove(nid)
        result = (
            has_source,
            has_holdings,
            has_watchlist,
            tuple(wl_ids),
            ranked,
            scored,
            has_order_event,
            deduplicate_computed_meta(tuple(computed)),
        )
        if only_port is None:
            memo[nid] = result
        return result

    def node_output_caps(
        node: Node,
    ) -> tuple[bool, bool, bool, tuple[str, ...], bool, bool, bool, tuple[ComputedFieldMeta, ...]]:
        cfg = node.config
        if isinstance(cfg, TriggerNode):
            if isinstance(cfg.schedule, WatchlistEventSchedule):
                wids = (cfg.schedule.watchlist_id,) if cfg.schedule.watchlist_id.strip() else ()
                return False, False, True, wids, False, False, False, ()
            if isinstance(cfg.schedule, OrderEventSchedule):
                return False, True, False, (), False, False, True, ()
            return False, False, False, (), False, False, False, ()
        if isinstance(cfg, SourceNode):
            return True, False, False, (), False, False, False, ()
        if isinstance(cfg, WatchlistNode):
            wids = (cfg.watchlist_id,) if cfg.watchlist_id.strip() else ()
            return False, False, True, wids, False, False, False, ()
        if isinstance(cfg, PositionsNode):
            return False, True, False, (), False, False, False, ()
        s_src, s_hold, s_wl, s_wl_ids, s_rank, s_score, s_oe, s_comp = upstream_caps(node.node_id)
        if isinstance(cfg, SetNode):
            return s_src, s_hold, s_wl, s_wl_ids, False, False, s_oe, s_comp
        if isinstance(cfg, SortNode):
            return s_src, s_hold, s_wl, s_wl_ids, True, cfg.method != "lexicographic", s_oe, s_comp
        if isinstance(cfg, ComputeNode):
            local = compute_node_emitted_fields(node)
            return s_src, s_hold, s_wl, s_wl_ids, s_rank, s_score, s_oe, deduplicate_computed_meta((*s_comp, *local))
        return s_src, s_hold, s_wl, s_wl_ids, s_rank, s_score, s_oe, s_comp

    has_source, has_holdings, has_watchlist, wl_ids, ranked, scored, has_order_event, upstream_computed = upstream_caps(
        node_id, only_port=port_id
    )
    if (isinstance(target.config, RouteNode) and bool(target.config.unit_ids)) or (
        isinstance(target.config, TradeNode) and target.config.unit_scope == "fixed" and bool(target.config.unit_ids)
    ):
        has_holdings = True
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

    fields: list[AvailableFieldInfo] = [_static_info(spec) for spec in MARKET_FIELD_SPECS]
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
    if has_holdings:
        fields.extend(_static_info(spec) for spec in POSITION_FIELD_SPECS)
    if ranked:
        fields.extend(_static_info(spec) for spec in SORT_FIELD_SPECS if spec.field != "score" or scored)
    if has_order_event:
        fields.extend(_static_info(spec) for spec in EVENT_FIELD_SPECS)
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
        ]
    return tuple(fields)
