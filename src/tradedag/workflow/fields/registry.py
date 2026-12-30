from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, Protocol

from tradedag_sdk.data import History, InputSpec, Quote, SecurityFacts, Stamp
from tradedag_sdk.types import PositionKey, Problem, Rejected, Security, Subject

from tradedag.formula.language import POSITION, language_catalog
from tradedag.formula.models import FieldNamespace, FieldRefValue, PositionContext, ValueUnit
from tradedag.kernel.types import CHANGE_TOPICS, security_rules_catalog
from tradedag.market.models import MarketData
from tradedag.trading.models import FillRecord, OpenOrderSnapshot, Position, Unit
from tradedag.workflow.models import (
    BUY_SIZING_MODES,
    REBALANCE_SIZING_MODES,
    SELL_SIZING_MODES,
    CancelNode,
    ComputedField,
    ComputedFormulaOutputs,
    ComputedValue,
    ComputeNode,
    ConditionGroup,
    ConfirmationRule,
    Graph,
    ManualSchedule,
    Member,
    Node,
    NodeConfig,
    OpenOrdersNode,
    OrderEventSchedule,
    PositionLimitNode,
    PositionsNode,
    PricingMode,
    RouteNode,
    RouteRule,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TradeAction,
    TradeNode,
    TradeSizingMode,
    TriggerNode,
    WatchlistEventSchedule,
    WatchlistNode,
    WatchlistWriteNode,
    default_pricing_for_mode,
    default_schedule_for_mode,
    default_trade_node,
    default_trade_pricing,
    default_trade_sizing,
    node_ports,
    trade_rules_catalog,
)

type FieldCategory = Literal[
    "market",
    "source",
    "advice",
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
DEFAULT_EXPRESSION_INPUT_SPEC = InputSpec("day", "none", False, 120)
MEMBER_EVAL_ERROR_CODES: frozenset[str] = frozenset(
    {"missing_input", "history_short", "warmup_short", "division_by_zero", "overflow"}
)
LIVE_QUOTE_FIELDS: frozenset[str] = frozenset(
    {"last", "change_pct", "high", "low", "volume_shares", "amount", "iopv", "premium_rate"}
)

_ALL_PRICING_MODES: tuple[PricingMode, ...] = (
    "counterparty",
    "same_side",
    "bid",
    "ask",
    "last",
    "fixed",
    "previous_close",
    "open",
    "upper_limit",
    "lower_limit",
    "field",
    "formula",
)
_ALL_ACTIONS: tuple[TradeAction, ...] = ("buy", "sell", "rebalance")
_ALL_SCHEDULE_MODES: tuple[Literal["manual", "daily", "interval", "watchlist_event", "order_event"], ...] = (
    "manual",
    "daily",
    "interval",
    "watchlist_event",
    "order_event",
)
_INVALID_FIELD_PREFIX: dict[str, str] = {
    "market": "不支持的行情字段",
    "unit": "不支持的单元字段",
    "position": "不支持的持仓字段",
    "trade": "不支持的交易事实字段",
    "open_order": "不支持的在途委托字段",
    "source": "不支持的来源字段",
    "advice": "不支持的仓位建议字段",
    "sort": "不支持的排序字段",
}


@dataclass(frozen=True)
class FieldResult:
    """
    单个成员针对某一字段引用求值后的结果，携带解析后的成员、有限数值或不可计算原因。
    """

    member: Member
    value: float | None = None
    problem: Problem | None = None
    data_backed: bool = False


@dataclass(frozen=True)
class FieldPrefetchSpec:
    """
    字段求值所需的数据预取声明，覆盖实时行情、基本面事实、历史 K 线与账本快照依赖。
    """

    quote_fields: tuple[str, ...] = ()
    fact_fields: tuple[str, ...] = ()
    history_field: str | None = None
    needs_unit: bool = False
    needs_positions: bool = False
    needs_fills: bool = False
    needs_open_orders: bool = False
    live_quote: bool = False


class FieldEvalContext(Protocol):
    """
    字段求值器向批量求值引擎读取行情、历史、单元账本与记录成员证据的最小上下文协议。
    """

    @property
    def node_id(self) -> str: ...

    @property
    def now(self) -> datetime: ...

    @property
    def day(self) -> date: ...

    @property
    def ttl(self) -> int: ...

    @property
    def deadline(self) -> datetime: ...

    @property
    def market(self) -> MarketData: ...

    def resolved_member(self, member: Member) -> Member: ...

    def add_member_evidence(self, subject: Subject, stamp: Stamp, ttl: int | None = None) -> None: ...

    def fetch_quotes_batch(
        self,
        members: Sequence[Member],
        fields: Sequence[str],
        *,
        security_override: Security | None = None,
    ) -> None: ...

    def lookup_quote(self, security: Security, fields: frozenset[str]) -> Quote | Problem | None: ...

    def fetch_facts_batch(
        self,
        members: Sequence[Member],
        fields: Sequence[str],
        *,
        security_override: Security | None = None,
    ) -> None: ...

    def lookup_facts(self, security: Security, fields: frozenset[str]) -> SecurityFacts | Problem | None: ...

    def get_history(self, security: Security, spec: InputSpec, member: Member) -> History: ...

    def get_unit(self, unit_id: str, subject: Subject) -> Unit | None: ...

    def get_unit_positions(self, unit_id: str, subject: Subject) -> dict[Security, Position]: ...

    def get_unit_day_start(self, unit_id: str, subject: Subject) -> dict[Security, int]: ...

    def compute_unit_valuation(
        self,
        unit_id: str,
        subject: Subject,
    ) -> tuple[Decimal | None, Decimal | None, Problem | None]: ...

    def get_position_context(
        self,
        pos_key: PositionKey,
        last_price: Decimal | None,
        need_held_days: bool,
        subject: Subject,
    ) -> PositionContext: ...

    def get_unit_trade_fills(self, unit_id: str, subject: Subject) -> tuple[FillRecord, ...]: ...

    def get_unit_open_orders(self, unit_id: str, subject: Subject) -> tuple[OpenOrderSnapshot, ...]: ...

    def get_position_advice(self) -> tuple[Decimal, Stamp]: ...


type FieldEvaluator = Callable[
    [
        FieldEvalContext,
        FieldRefValue,
        Sequence[Member],
        FieldSpec,
        bool,
        Mapping[Subject, Mapping[str, ComputedValue]],
    ],
    dict[Subject, FieldResult],
]

type DynamicFieldEvaluator = Callable[
    [
        FieldEvalContext,
        FieldRefValue,
        Sequence[Member],
        bool,
        Mapping[Subject, Mapping[str, ComputedValue]],
    ],
    dict[Subject, FieldResult],
]


@dataclass(frozen=True)
class FieldSpec:
    """
    宿主内置的直接业务字段定义，统一声明元数据、预取依赖与求值器。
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
    prefetch: FieldPrefetchSpec = FieldPrefetchSpec()
    evaluate: FieldEvaluator | None = None


StaticFieldSpec = FieldSpec


@dataclass(frozen=True)
class WatchlistFieldMeta:
    """
    股票池入池快照中可供下游引用的显式命名字段元数据。
    """

    name: str
    unit: ValueUnit = "number"
    description: str = ""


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
    computed_fields: tuple[ComputedFieldMeta, ...] = ()
    holding_unit_ids: frozenset[str] = frozenset()
    source_strategies: frozenset[str] = frozenset()


def position_subject(member: Member) -> PositionKey | None:
    """
    从成员主体、单单元归属、单持仓或单在途委托中推导唯一持仓键；归属不唯一时返回空。
    """
    if isinstance(member.subject, PositionKey):
        return member.subject
    if len(member.unit_ids) == 1:
        return PositionKey(member.unit_ids[0], member.security)
    if len(member.holdings) == 1:
        return PositionKey(member.holdings[0].unit_id, member.security)
    if len(member.open_orders) == 1:
        return PositionKey(member.open_orders[0].unit_id, member.security)
    return None


def lookup_computed_value(
    member: Member,
    field_name: str,
    source_node_id: str | None,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> ComputedValue | None:
    """
    按名称与可选来源节点查找成员的命名计算字段；优先读取本节点顺序先算字段，异源同名未消歧时返回无效问题。
    """
    if source_node_id is None:
        local = local_computed.get(member.subject, {}).get(field_name)
        if local is not None:
            return local
    matches = [
        cv
        for cv in member.computed_fields
        if cv.name == field_name and (source_node_id is None or cv.source_node_id == source_node_id)
    ]
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        return ComputedValue(
            source_node_id="",
            source_node_name="",
            name=field_name,
            value=None,
            problem=Problem("invalid", f"计算字段「{field_name}」存在多个来源，请指定来源节点", field=field_name),
        )
    return None


FIELD_REGISTRY: dict[tuple[FieldNamespace, str], FieldSpec] = {}
MARKET_FIELD_SPECS: tuple[FieldSpec, ...] = ()
SOURCE_FIELD_SPECS: tuple[FieldSpec, ...] = ()
ADVICE_FIELD_SPECS: tuple[FieldSpec, ...] = ()
WATCHLIST_FIELD_SPECS: tuple[FieldSpec, ...] = ()
UNIT_FIELD_SPECS: tuple[FieldSpec, ...] = ()
POSITION_FIELD_SPECS: tuple[FieldSpec, ...] = ()
TRADE_FIELD_SPECS: tuple[FieldSpec, ...] = ()
OPEN_ORDER_SUMMARY_FIELD_SPECS: tuple[FieldSpec, ...] = ()
OPEN_ORDER_DETAIL_FIELD_SPECS: tuple[FieldSpec, ...] = ()
OPEN_ORDER_FIELD_SPECS: tuple[FieldSpec, ...] = ()
SORT_FIELD_SPECS: tuple[FieldSpec, ...] = ()
EVENT_FIELD_SPECS: tuple[FieldSpec, ...] = ()

MARKET_FIELDS_BY_NAME: dict[str, FieldSpec] = {}
SOURCE_FIELDS_BY_NAME: dict[str, FieldSpec] = {}
ADVICE_FIELDS_BY_NAME: dict[str, FieldSpec] = {}
WATCHLIST_FIELDS_BY_NAME: dict[str, FieldSpec] = {}
UNIT_FIELDS_BY_NAME: dict[str, FieldSpec] = {}
POSITION_FIELDS_BY_NAME: dict[str, FieldSpec] = {}
TRADE_FIELDS_BY_NAME: dict[str, FieldSpec] = {}
OPEN_ORDER_FIELDS_BY_NAME: dict[str, FieldSpec] = {}
SORT_FIELDS_BY_NAME: dict[str, FieldSpec] = {}
EVENT_FIELDS_BY_NAME: dict[str, FieldSpec] = {}

_LANGUAGE_POSITION_TOKENS = frozenset(POSITION)
POSITION_EXPRESSION_TOKENS: frozenset[str] = frozenset()
BUILTIN_EXPRESSION_FIELD_MAP: dict[str, tuple[FieldNamespace, str]] = {}
_DYNAMIC_EVALUATORS: dict[FieldNamespace, DynamicFieldEvaluator] = {}


def _register_builtin_fields(
    *,
    market_specs: tuple[FieldSpec, ...],
    source_specs: tuple[FieldSpec, ...],
    advice_specs: tuple[FieldSpec, ...],
    watchlist_specs: tuple[FieldSpec, ...],
    unit_specs: tuple[FieldSpec, ...],
    position_specs: tuple[FieldSpec, ...],
    trade_specs: tuple[FieldSpec, ...],
    open_order_summary_specs: tuple[FieldSpec, ...],
    open_order_detail_specs: tuple[FieldSpec, ...],
    sort_specs: tuple[FieldSpec, ...],
    event_specs: tuple[FieldSpec, ...],
    dynamic_evaluators: Mapping[FieldNamespace, DynamicFieldEvaluator],
) -> None:
    global MARKET_FIELD_SPECS
    global SOURCE_FIELD_SPECS
    global ADVICE_FIELD_SPECS
    global WATCHLIST_FIELD_SPECS
    global UNIT_FIELD_SPECS
    global POSITION_FIELD_SPECS
    global TRADE_FIELD_SPECS
    global OPEN_ORDER_SUMMARY_FIELD_SPECS
    global OPEN_ORDER_DETAIL_FIELD_SPECS
    global OPEN_ORDER_FIELD_SPECS
    global SORT_FIELD_SPECS
    global EVENT_FIELD_SPECS
    global POSITION_EXPRESSION_TOKENS

    MARKET_FIELD_SPECS = market_specs
    SOURCE_FIELD_SPECS = source_specs
    ADVICE_FIELD_SPECS = advice_specs
    WATCHLIST_FIELD_SPECS = watchlist_specs
    UNIT_FIELD_SPECS = unit_specs
    POSITION_FIELD_SPECS = position_specs
    TRADE_FIELD_SPECS = trade_specs
    OPEN_ORDER_SUMMARY_FIELD_SPECS = open_order_summary_specs
    OPEN_ORDER_DETAIL_FIELD_SPECS = open_order_detail_specs
    OPEN_ORDER_FIELD_SPECS = (*open_order_summary_specs, *open_order_detail_specs)
    SORT_FIELD_SPECS = sort_specs
    EVENT_FIELD_SPECS = event_specs

    MARKET_FIELDS_BY_NAME.clear()
    MARKET_FIELDS_BY_NAME.update({spec.field: spec for spec in MARKET_FIELD_SPECS})
    SOURCE_FIELDS_BY_NAME.clear()
    SOURCE_FIELDS_BY_NAME.update({spec.field: spec for spec in SOURCE_FIELD_SPECS})
    ADVICE_FIELDS_BY_NAME.clear()
    ADVICE_FIELDS_BY_NAME.update({spec.field: spec for spec in ADVICE_FIELD_SPECS})
    WATCHLIST_FIELDS_BY_NAME.clear()
    WATCHLIST_FIELDS_BY_NAME.update({spec.field: spec for spec in WATCHLIST_FIELD_SPECS})
    UNIT_FIELDS_BY_NAME.clear()
    UNIT_FIELDS_BY_NAME.update({spec.field: spec for spec in UNIT_FIELD_SPECS})
    POSITION_FIELDS_BY_NAME.clear()
    POSITION_FIELDS_BY_NAME.update({spec.field: spec for spec in POSITION_FIELD_SPECS})
    TRADE_FIELDS_BY_NAME.clear()
    TRADE_FIELDS_BY_NAME.update({spec.field: spec for spec in TRADE_FIELD_SPECS})
    OPEN_ORDER_FIELDS_BY_NAME.clear()
    OPEN_ORDER_FIELDS_BY_NAME.update({spec.field: spec for spec in OPEN_ORDER_FIELD_SPECS})
    SORT_FIELDS_BY_NAME.clear()
    SORT_FIELDS_BY_NAME.update({spec.field: spec for spec in SORT_FIELD_SPECS})
    EVENT_FIELDS_BY_NAME.clear()
    EVENT_FIELDS_BY_NAME.update({spec.field: spec for spec in EVENT_FIELD_SPECS})

    FIELD_REGISTRY.clear()
    all_specs = (
        *MARKET_FIELD_SPECS,
        *SOURCE_FIELD_SPECS,
        *ADVICE_FIELD_SPECS,
        *WATCHLIST_FIELD_SPECS,
        *UNIT_FIELD_SPECS,
        *POSITION_FIELD_SPECS,
        *TRADE_FIELD_SPECS,
        *OPEN_ORDER_FIELD_SPECS,
        *SORT_FIELD_SPECS,
        *EVENT_FIELD_SPECS,
    )
    for spec in all_specs:
        FIELD_REGISTRY[(spec.namespace, spec.field)] = spec

    POSITION_EXPRESSION_TOKENS = frozenset(
        spec.expression_token for spec in POSITION_FIELD_SPECS if spec.expression_token not in _LANGUAGE_POSITION_TOKENS
    )

    BUILTIN_EXPRESSION_FIELD_MAP.clear()
    BUILTIN_EXPRESSION_FIELD_MAP.update(
        {
            **{spec.expression_token: (spec.namespace, spec.field) for spec in SOURCE_FIELD_SPECS},
            **{spec.expression_token: (spec.namespace, spec.field) for spec in ADVICE_FIELD_SPECS},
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
    )

    _DYNAMIC_EVALUATORS.clear()
    _DYNAMIC_EVALUATORS.update(dynamic_evaluators)


def extract_field_prefetch(ref: FieldRefValue) -> FieldPrefetchSpec:
    """
    依据字段引用返回其声明的预取依赖；动态或未知字段返回空预取规格。
    """
    spec = FIELD_REGISTRY.get((ref.namespace, ref.field))
    return spec.prefetch if spec is not None else FieldPrefetchSpec()


def _eval_unknown_watchlist_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
) -> dict[Subject, FieldResult]:
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        if member.watchlist_snapshot is None:
            prob = Problem(
                "missing_input",
                "当前股票缺少股票池入池快照",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
        else:
            prob = Problem(
                "invalid",
                f"不支持的股票池字段 {op.field}",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
        out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
    return out


def _eval_unknown_event_field(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
) -> dict[Subject, FieldResult]:
    out: dict[Subject, FieldResult] = {}
    for member in members:
        updated = ctx.resolved_member(member)
        if member.order_event is None:
            prob = Problem(
                "missing_input",
                "当前股票缺少委托事件事实",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
        else:
            prob = Problem(
                "invalid",
                f"不支持的委托事件字段 {op.field}",
                node_id=ctx.node_id,
                subject=member.subject,
                field=op.field,
            )
        out[member.subject] = FieldResult(updated, problem=prob, data_backed=False)
    return out


def evaluate_field_ref(
    ctx: FieldEvalContext,
    op: FieldRefValue,
    members: Sequence[Member],
    *,
    rank_data_backed: bool,
    local_computed: Mapping[Subject, Mapping[str, ComputedValue]],
) -> dict[Subject, FieldResult]:
    """
    将字段引用分发至对应的动态或静态字段求值器，并返回按成员主体索引的求值结果。
    """
    dynamic = _DYNAMIC_EVALUATORS.get(op.namespace)
    if dynamic is not None:
        return dynamic(ctx, op, members, rank_data_backed, local_computed)
    spec = FIELD_REGISTRY.get((op.namespace, op.field))
    if spec is not None and spec.evaluate is not None:
        return spec.evaluate(ctx, op, members, spec, rank_data_backed, local_computed)
    if op.namespace == "watchlist":
        return _eval_unknown_watchlist_field(ctx, op, members)
    if op.namespace == "event":
        return _eval_unknown_event_field(ctx, op, members)
    invalid_prefix = _INVALID_FIELD_PREFIX.get(op.namespace)
    if invalid_prefix is not None:
        raise Rejected(Problem("invalid", f"{invalid_prefix} {op.field}", node_id=ctx.node_id, field=op.field))
    raise Rejected(Problem("invalid", f"不支持的字段命名空间 {op.namespace}", node_id=ctx.node_id))


def builtin_expression_tokens(
    *,
    has_strategy_hit_count: bool = False,
    has_watchlist: bool = False,
    has_order_event: bool = False,
    ranked: bool = False,
    scored: bool = False,
    has_unit_scope: bool = False,
) -> set[str]:
    """
    按当前节点上游能力从静态字段表推导可用内联表达式内置变量名，避免在校验器中硬编码中文字段名。
    """
    tokens: set[str] = {spec.expression_token for spec in ADVICE_FIELD_SPECS}
    if has_strategy_hit_count:
        tokens.update(spec.expression_token for spec in SOURCE_FIELD_SPECS)
    if has_watchlist:
        tokens.update(spec.expression_token for spec in WATCHLIST_FIELD_SPECS)
    if has_order_event:
        tokens.update(spec.expression_token for spec in EVENT_FIELD_SPECS)
    if ranked:
        tokens.add(SORT_FIELDS_BY_NAME["rank"].expression_token)
    if scored:
        tokens.add(SORT_FIELDS_BY_NAME["score"].expression_token)
    if has_unit_scope:
        for token, (ns, _field) in BUILTIN_EXPRESSION_FIELD_MAP.items():
            if ns in UNIT_SCOPED_NAMESPACES:
                tokens.add(token)
    return tokens


def _serialize_static_specs(specs: tuple[FieldSpec, ...]) -> list[dict[str, Any]]:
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
        "source": _serialize_static_specs(SOURCE_FIELD_SPECS),
        "advice": _serialize_static_specs(ADVICE_FIELD_SPECS),
        "watchlist": _serialize_static_specs(WATCHLIST_FIELD_SPECS),
        "unit": _serialize_static_specs(UNIT_FIELD_SPECS),
        "position": _serialize_static_specs(POSITION_FIELD_SPECS),
        "trade": _serialize_static_specs(TRADE_FIELD_SPECS),
        "open_order_summary": _serialize_static_specs(OPEN_ORDER_SUMMARY_FIELD_SPECS),
        "open_order_detail": _serialize_static_specs(OPEN_ORDER_DETAIL_FIELD_SPECS),
        "sort": _serialize_static_specs(SORT_FIELD_SPECS),
        "event": _serialize_static_specs(EVENT_FIELD_SPECS),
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
            computed_fields=emitted,
            holding_unit_ids=upstream.holding_unit_ids,
            source_strategies=upstream.source_strategies,
        )
    return upstream


def available_fields(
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

    memo: dict[str, GraphCapabilities] = {}
    visiting: set[str] = set()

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
        result = merge_upstream_capabilities(src_caps)
        if only_port is None:
            memo[nid] = result
        return result

    caps = upstream_caps(node_id, only_port=port_id)
    has_source = caps.has_source
    has_units = caps.has_units
    has_open_orders = caps.has_open_orders
    has_watchlist = caps.has_watchlist
    wl_ids = caps.watchlist_ids
    ranked = caps.ranked
    scored = caps.scored
    has_order_event = caps.has_order_event
    upstream_computed = caps.computed_fields
    if (
        isinstance(target.config, RouteNode)
        and target.config.unit_ids
        or isinstance(target.config, (TradeNode, CancelNode, PositionLimitNode))
        and target.config.unit_scope == "fixed"
        and target.config.unit_ids
    ):
        has_units = True
    local_computed: tuple[ComputedFieldMeta, ...] = ()
    if isinstance(target.config, ComputeNode) and field_index is not None:
        local_computed = compute_node_emitted_fields(target, limit=field_index)

    all_computed = deduplicate_computed_meta((*upstream_computed, *local_computed))
    name_counts = Counter(meta.name for meta in all_computed)

    def _static_info(spec: FieldSpec) -> AvailableFieldInfo:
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

    fields: list[AvailableFieldInfo] = [
        *(_static_info(spec) for spec in MARKET_FIELD_SPECS),
        *(_static_info(spec) for spec in ADVICE_FIELD_SPECS),
    ]
    if isinstance(target.config, PositionLimitNode) and not incoming.get(node_id):
        if has_units:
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
                    description=f"来自计算节点「{meta.source_node_name}」的命名字段"
                    if collision
                    else "上游命名计算字段",
                )
            )

    needle = query.strip().lower()
    if needle:
        static_keywords = {key: spec.keywords for key, spec in FIELD_REGISTRY.items() if spec.keywords}
        fields = [
            f
            for f in fields
            if needle in f.label.lower()
            or needle in f.display_label.lower()
            or needle in f.field.lower()
            or needle in f.expression_token.lower()
            or (f.source_label is not None and needle in f.source_label.lower())
            or needle in f.description.lower()
            or any(needle in kw.lower() for kw in static_keywords.get((f.namespace, f.field), ()))
        ]
    return tuple(fields)


collect_available_fields = available_fields


def node_types_catalog() -> tuple[dict[str, Any], ...]:
    """
    导出 15 类原生工作流节点的分类、输入集合类型、默认端口契约及默认配置模板。
    """
    stocks = ("stocks",)
    samples: tuple[
        tuple[str, str, Literal["trigger", "fetch", "process", "action"], tuple[str, ...], NodeConfig],
        ...,
    ] = (
        ("trigger", "触发入口", "trigger", (), TriggerNode("trigger", "触发入口", ManualSchedule("manual"))),
        ("source", "选股来源", "fetch", (), SourceNode("source", "", "")),
        ("watchlist", "读取股票池", "fetch", (), WatchlistNode("watchlist", "")),
        ("positions", "读取持仓", "fetch", (), PositionsNode("positions", ())),
        ("open_orders", "在途委托", "fetch", (), OpenOrdersNode("open_orders", (), None, "current_workflow")),
        ("securities", "指定股票", "fetch", (), SecuritiesNode("securities", ())),
        (
            "route",
            "条件分流",
            "process",
            stocks,
            RouteNode("route", (RouteRule("rule-1", "满足", ConditionGroup("all", ())),), match_mode="exclusive"),
        ),
        ("compute", "计算", "process", stocks, ComputeNode("compute", ())),
        ("set", "集合运算", "process", stocks, SetNode("set", "union")),
        ("sort", "排序", "process", stocks, SortNode("sort", "single", ())),
        ("take", "截取", "process", stocks, TakeNode("take", 5)),
        ("watchlist_write", "写入股票池", "action", stocks, WatchlistWriteNode("watchlist_write", "", "add")),
        ("trade", "交易", "action", stocks, default_trade_node("buy")),
        ("cancel", "撤单", "action", stocks, CancelNode("cancel", "inherit", (), None, "current_workflow")),
        ("position_limit", "设置单元仓位", "action", stocks, PositionLimitNode()),
    )
    return tuple(
        {
            "kind": kind,
            "name": name,
            "category": category,
            "input_types": input_types,
            "ports": node_ports(cfg),
            "default_config": cfg,
        }
        for kind, name, category, input_types, cfg in samples
    )


def node_templates_catalog() -> dict[str, Any]:
    """
    导出节点模式切换模板、动态端口变体及默认 K 线输入与确认规则配置。
    """
    all_sizing_modes: tuple[TradeSizingMode, ...] = tuple(
        dict.fromkeys((*BUY_SIZING_MODES, *SELL_SIZING_MODES, *REBALANCE_SIZING_MODES))
    )
    default_trigger = TriggerNode("trigger", "触发入口", ManualSchedule("manual"))
    route_ports = node_ports(RouteNode("route", ()))
    return {
        "default_inputs": InputSpec(
            DEFAULT_EXPRESSION_INPUT_SPEC.period,
            DEFAULT_EXPRESSION_INPUT_SPEC.adjustment,
            DEFAULT_EXPRESSION_INPUT_SPEC.include_in_progress,
            DEFAULT_EXPRESSION_INPUT_SPEC.window,
        ),
        "default_confirmation": ConfirmationRule(),
        "trigger_defaults": {
            "run_seconds": default_trigger.run_seconds,
            "result_seconds": default_trigger.result_seconds,
            "plan_seconds": default_trigger.plan_seconds,
        },
        "schedules": {mode: default_schedule_for_mode(mode) for mode in _ALL_SCHEDULE_MODES},
        "trade_sizings": {mode: default_trade_sizing("buy", mode) for mode in all_sizing_modes},
        "action_default_sizings": {action: default_trade_sizing(action) for action in _ALL_ACTIONS},
        "pricings": {mode: default_pricing_for_mode(mode) for mode in _ALL_PRICING_MODES},
        "action_default_pricings": {action: default_trade_pricing(action) for action in _ALL_ACTIONS},
        "set_ports": {
            "union": node_ports(SetNode("set", "union")),
            "intersection": node_ports(SetNode("set", "intersection")),
            "difference": node_ports(SetNode("set", "difference")),
        },
        "trigger_ports": {
            "timed": node_ports(default_trigger),
            "event": node_ports(
                TriggerNode("trigger", "触发入口", WatchlistEventSchedule("watchlist_event", "", "joined"))
            ),
        },
        "route_fixed_ports": route_ports,
    }


def field_catalog_payload() -> dict[str, Any]:
    """
    汇总静态字段目录、公式语言目录、事件主题、证券与交易规则以及节点目录和模板负载。
    """
    return {
        "fields": static_field_catalog(),
        "language": language_catalog(),
        "change_topics": list(CHANGE_TOPICS),
        "security_rules": security_rules_catalog(),
        "trade_rules": trade_rules_catalog(),
        "node_types": list(node_types_catalog()),
        "node_templates": node_templates_catalog(),
    }


__all__ = [
    "ADVICE_FIELDS_BY_NAME",
    "ADVICE_FIELD_SPECS",
    "BUILTIN_EXPRESSION_FIELD_MAP",
    "DEFAULT_EXPRESSION_INPUT_SPEC",
    "EVENT_FIELDS_BY_NAME",
    "EVENT_FIELD_SPECS",
    "FIELD_REGISTRY",
    "LIVE_QUOTE_FIELDS",
    "MARKET_FIELDS_BY_NAME",
    "MARKET_FIELD_SPECS",
    "MEMBER_EVAL_ERROR_CODES",
    "OPEN_ORDER_DETAIL_FIELD_SPECS",
    "OPEN_ORDER_FIELDS_BY_NAME",
    "OPEN_ORDER_FIELD_SPECS",
    "OPEN_ORDER_SUMMARY_FIELD_SPECS",
    "POSITION_EXPRESSION_TOKENS",
    "POSITION_FIELDS_BY_NAME",
    "POSITION_FIELD_SPECS",
    "SORT_FIELDS_BY_NAME",
    "SORT_FIELD_SPECS",
    "SOURCE_FIELDS_BY_NAME",
    "SOURCE_FIELD_SPECS",
    "TRADE_FIELDS_BY_NAME",
    "TRADE_FIELD_SPECS",
    "UNIT_FIELDS_BY_NAME",
    "UNIT_FIELD_SPECS",
    "UNIT_SCOPED_NAMESPACES",
    "WATCHLIST_FIELDS_BY_NAME",
    "WATCHLIST_FIELD_SPECS",
    "AvailableFieldInfo",
    "ComputedFieldMeta",
    "DynamicFieldEvaluator",
    "FieldCategory",
    "FieldEvalContext",
    "FieldEvaluator",
    "FieldPrefetchSpec",
    "FieldResult",
    "FieldSpec",
    "GraphCapabilities",
    "StaticFieldSpec",
    "WatchlistFieldMeta",
    "available_fields",
    "builtin_expression_tokens",
    "collect_available_fields",
    "compute_node_emitted_fields",
    "deduplicate_computed_meta",
    "evaluate_field_ref",
    "extract_field_prefetch",
    "field_catalog_payload",
    "lookup_computed_value",
    "merge_upstream_capabilities",
    "node_output_capabilities",
    "node_templates_catalog",
    "node_types_catalog",
    "position_subject",
    "static_field_catalog",
]
