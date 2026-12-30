from __future__ import annotations

from . import context_fields, holding_fields, market_fields, registry

registry._register_builtin_fields(
    market_specs=market_fields.MARKET_FIELD_SPECS,
    source_specs=context_fields.SOURCE_FIELD_SPECS,
    advice_specs=context_fields.ADVICE_FIELD_SPECS,
    watchlist_specs=context_fields.WATCHLIST_FIELD_SPECS,
    unit_specs=holding_fields.UNIT_FIELD_SPECS,
    position_specs=holding_fields.POSITION_FIELD_SPECS,
    trade_specs=holding_fields.TRADE_FIELD_SPECS,
    open_order_summary_specs=holding_fields.OPEN_ORDER_SUMMARY_FIELD_SPECS,
    open_order_detail_specs=holding_fields.OPEN_ORDER_DETAIL_FIELD_SPECS,
    sort_specs=context_fields.SORT_FIELD_SPECS,
    event_specs=context_fields.EVENT_FIELD_SPECS,
    dynamic_evaluators={
        "watchlist_field": context_fields.evaluate_watchlist_field,
        "computed": context_fields.evaluate_computed_field,
    },
)

ADVICE_FIELD_SPECS = registry.ADVICE_FIELD_SPECS
ADVICE_FIELDS_BY_NAME = registry.ADVICE_FIELDS_BY_NAME
BUILTIN_EXPRESSION_FIELD_MAP = registry.BUILTIN_EXPRESSION_FIELD_MAP
DEFAULT_EXPRESSION_INPUT_SPEC = registry.DEFAULT_EXPRESSION_INPUT_SPEC
EVENT_FIELD_SPECS = registry.EVENT_FIELD_SPECS
EVENT_FIELDS_BY_NAME = registry.EVENT_FIELDS_BY_NAME
FIELD_REGISTRY = registry.FIELD_REGISTRY
LIVE_QUOTE_FIELDS = registry.LIVE_QUOTE_FIELDS
MARKET_FIELD_SPECS = registry.MARKET_FIELD_SPECS
MARKET_FIELDS_BY_NAME = registry.MARKET_FIELDS_BY_NAME
MEMBER_EVAL_ERROR_CODES = registry.MEMBER_EVAL_ERROR_CODES
OPEN_ORDER_DETAIL_FIELD_SPECS = registry.OPEN_ORDER_DETAIL_FIELD_SPECS
OPEN_ORDER_FIELD_SPECS = registry.OPEN_ORDER_FIELD_SPECS
OPEN_ORDER_FIELDS_BY_NAME = registry.OPEN_ORDER_FIELDS_BY_NAME
OPEN_ORDER_SUMMARY_FIELD_SPECS = registry.OPEN_ORDER_SUMMARY_FIELD_SPECS
POSITION_EXPRESSION_TOKENS = registry.POSITION_EXPRESSION_TOKENS
POSITION_FIELD_SPECS = registry.POSITION_FIELD_SPECS
POSITION_FIELDS_BY_NAME = registry.POSITION_FIELDS_BY_NAME
SORT_FIELD_SPECS = registry.SORT_FIELD_SPECS
SORT_FIELDS_BY_NAME = registry.SORT_FIELDS_BY_NAME
SOURCE_FIELD_SPECS = registry.SOURCE_FIELD_SPECS
SOURCE_FIELDS_BY_NAME = registry.SOURCE_FIELDS_BY_NAME
TRADE_FIELD_SPECS = registry.TRADE_FIELD_SPECS
TRADE_FIELDS_BY_NAME = registry.TRADE_FIELDS_BY_NAME
UNIT_FIELD_SPECS = registry.UNIT_FIELD_SPECS
UNIT_FIELDS_BY_NAME = registry.UNIT_FIELDS_BY_NAME
UNIT_SCOPED_NAMESPACES = registry.UNIT_SCOPED_NAMESPACES
WATCHLIST_FIELD_SPECS = registry.WATCHLIST_FIELD_SPECS
WATCHLIST_FIELDS_BY_NAME = registry.WATCHLIST_FIELDS_BY_NAME

AvailableFieldInfo = registry.AvailableFieldInfo
ComputedFieldMeta = registry.ComputedFieldMeta
DynamicFieldEvaluator = registry.DynamicFieldEvaluator
FieldCategory = registry.FieldCategory
FieldEvalContext = registry.FieldEvalContext
FieldEvaluator = registry.FieldEvaluator
FieldPrefetchSpec = registry.FieldPrefetchSpec
FieldResult = registry.FieldResult
FieldSpec = registry.FieldSpec
GraphCapabilities = registry.GraphCapabilities
StaticFieldSpec = registry.StaticFieldSpec
WatchlistFieldMeta = registry.WatchlistFieldMeta

available_fields = registry.available_fields
builtin_expression_tokens = registry.builtin_expression_tokens
collect_available_fields = registry.collect_available_fields
compute_node_emitted_fields = registry.compute_node_emitted_fields
deduplicate_computed_meta = registry.deduplicate_computed_meta
evaluate_computed_field = context_fields.evaluate_computed_field
evaluate_field_ref = registry.evaluate_field_ref
evaluate_watchlist_field = context_fields.evaluate_watchlist_field
extract_field_prefetch = registry.extract_field_prefetch
field_catalog_payload = registry.field_catalog_payload
lookup_computed_value = registry.lookup_computed_value
merge_upstream_capabilities = registry.merge_upstream_capabilities
node_output_capabilities = registry.node_output_capabilities
node_templates_catalog = registry.node_templates_catalog
node_types_catalog = registry.node_types_catalog
position_subject = registry.position_subject
static_field_catalog = registry.static_field_catalog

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
    "evaluate_computed_field",
    "evaluate_field_ref",
    "evaluate_watchlist_field",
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
