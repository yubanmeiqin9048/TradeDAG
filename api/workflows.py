"""
P04 管理操作。宿主注册返回的路由并统一将业务拒绝及请求校验错误映射为 Problem。
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from api.forms import (
    AvailableField,
    AvailableFieldsRequest,
    AvailableFieldsResponse,
    DryRunRequest,
    DryRunResetRequest,
    FieldCatalogResponse,
    GraphInspection,
    Name,
    NodeTemplatesCatalog,
    NodeType,
    Permission,
    RetentionSettingsInput,
    SaveDraft,
    SaveGraph,
    Trigger,
    TriggerDefaultsCatalog,
)
from api.http import Key
from contracts.common import CHANGE_TOPICS, EntryImpact, Page, PositionKey, Security, Side, security_rules_catalog
from contracts.data import InputSpec
from contracts.dry_run import DryRunResetResult, DryRunResponse, EventSamplesResponse
from contracts.trace import RunStockTrace
from contracts.workflows import (
    BUY_SIZING_MODES,
    REBALANCE_SIZING_MODES,
    SELL_SIZING_MODES,
    CancelNode,
    ComputeNode,
    ConditionGroup,
    ConfirmationRule,
    Entry,
    EntryEvent,
    EntryEventKind,
    EntryEventStatus,
    EntryOverview,
    Graph,
    ManualSchedule,
    Member,
    MemberTrace,
    NodeConfig,
    NodeResult,
    OpenOrdersNode,
    OrderEventKind,
    OrderEventScope,
    PortResult,
    PositionsNode,
    PricingMode,
    RetentionSettings,
    Revision,
    RouteNode,
    RouteRule,
    Run,
    SavedRevision,
    ScheduleSkip,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TradeAction,
    TradeSizingMode,
    TriggerNode,
    UnitRiskEventChangeKind,
    UnitRiskNode,
    WatchlistEventChange,
    WatchlistEventSchedule,
    WatchlistNode,
    WatchlistWriteNode,
    Workflow,
    WorkflowDraft,
    WorkflowDraftState,
    default_pricing_for_mode,
    default_schedule_for_mode,
    default_trade_node,
    default_trade_pricing,
    default_trade_sizing,
    node_ports,
    trade_rules_catalog,
)
from factors.language import language_catalog
from scheduler.dry_run import DryRunEventInput
from scheduler.fields import collect_available_fields, static_field_catalog
from scheduler.graph import DEFAULT_EXPRESSION_INPUT_SPEC
from scheduler.service import WorkflowService

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]


async def _workflows(request: Request) -> WorkflowService:
    return request.app.state.workflows


type WorkflowsDep = Annotated[WorkflowService, Depends(_workflows)]

router = APIRouter(prefix="/api/workbench", tags=["P04"])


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
_ALL_SCHEDULE_MODES: tuple[
    Literal["manual", "daily", "interval", "watchlist_event", "order_event", "unit_risk_event"], ...
] = (
    "manual",
    "daily",
    "interval",
    "watchlist_event",
    "order_event",
    "unit_risk_event",
)


def _node_templates_catalog() -> NodeTemplatesCatalog:
    all_sizing_modes: tuple[TradeSizingMode, ...] = tuple(
        dict.fromkeys((*BUY_SIZING_MODES, *SELL_SIZING_MODES, *REBALANCE_SIZING_MODES))
    )
    default_trigger = TriggerNode("trigger", "触发入口", ManualSchedule("manual"))
    route_ports = node_ports(RouteNode("route", ()))
    return NodeTemplatesCatalog(
        default_inputs=InputSpec(
            DEFAULT_EXPRESSION_INPUT_SPEC.period,
            DEFAULT_EXPRESSION_INPUT_SPEC.adjustment,
            DEFAULT_EXPRESSION_INPUT_SPEC.include_in_progress,
            DEFAULT_EXPRESSION_INPUT_SPEC.window,
        ),
        default_confirmation=ConfirmationRule(),
        trigger_defaults=TriggerDefaultsCatalog(
            run_seconds=default_trigger.run_seconds,
            result_seconds=default_trigger.result_seconds,
            plan_seconds=default_trigger.plan_seconds,
        ),
        schedules={m: default_schedule_for_mode(m) for m in _ALL_SCHEDULE_MODES},
        trade_sizings={m: default_trade_sizing("buy", m) for m in all_sizing_modes},
        action_default_sizings={a: default_trade_sizing(a) for a in _ALL_ACTIONS},
        pricings={m: default_pricing_for_mode(m) for m in _ALL_PRICING_MODES},
        action_default_pricings={a: default_trade_pricing(a) for a in _ALL_ACTIONS},
        set_ports={
            "union": node_ports(SetNode("set", "union")),
            "intersection": node_ports(SetNode("set", "intersection")),
            "difference": node_ports(SetNode("set", "difference")),
        },
        trigger_ports={
            "timed": node_ports(default_trigger),
            "event": node_ports(
                TriggerNode("trigger", "触发入口", WatchlistEventSchedule("watchlist_event", "", "joined"))
            ),
        },
        route_fixed_ports=route_ports,
    )


@router.get("/field-catalog", operation_id="field_catalog")
def field_catalog() -> FieldCatalogResponse:
    return FieldCatalogResponse.model_validate(
        {
            "fields": static_field_catalog(),
            "language": language_catalog(),
            "change_topics": list(CHANGE_TOPICS),
            "security_rules": security_rules_catalog(),
            "trade_rules": trade_rules_catalog(),
            "node_types": node_types(),
            "node_templates": _node_templates_catalog(),
        }
    )


@router.get("/node-types", operation_id="node_types")
def node_types() -> tuple[NodeType, ...]:
    stocks = ("stocks",)
    samples: tuple[
        tuple[str, str, Literal["trigger", "fetch", "process", "action"], tuple[str, ...], NodeConfig], ...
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
        ("unit_risk", "单元控仓", "action", (), UnitRiskNode("unit_risk", (), "allow_all")),
    )
    return tuple(
        NodeType(kind=k, name=n, category=cat, input_types=ins, ports=node_ports(cfg), default_config=cfg)
        for k, n, cat, ins, cfg in samples
    )


@router.get("/workflows", operation_id="list_workflows")
def list_workflows(service: WorkflowsDep, offset: Offset = 0, limit: Limit = 50) -> Page[Workflow]:
    return service.list_workflows(offset, limit)


@router.post("/workflows", operation_id="create_workflow")
def create_workflow(service: WorkflowsDep, body: Name) -> Workflow:
    return service.create(body.name)


@router.get("/workflows/{workflow_id}", operation_id="get_workflow")
def get_workflow(service: WorkflowsDep, workflow_id: str) -> Workflow:
    return service.get_workflow(workflow_id)


@router.patch("/workflows/{workflow_id}", operation_id="rename_workflow")
def rename_workflow(service: WorkflowsDep, workflow_id: str, body: Name) -> Workflow:
    return service.rename(workflow_id, body.name)


@router.post("/workflows/{workflow_id}/copy", operation_id="copy_workflow")
def copy_workflow(service: WorkflowsDep, workflow_id: str, body: Name) -> Workflow:
    return service.copy(workflow_id, body.name)


def _register_control(action: Literal["archive", "restore", "pause", "resume"]) -> None:
    @router.post("/workflows/{workflow_id}/" + action, operation_id=f"{action}_workflow")
    def control(service: WorkflowsDep, workflow_id: str) -> Workflow:
        return service.control(workflow_id, action)


for _action in ("archive", "restore", "pause", "resume"):
    _register_control(_action)


@router.put("/workflows/{workflow_id}/authorization", operation_id="set_authorization")
def authorization(service: WorkflowsDep, workflow_id: str, body: Permission) -> Workflow:
    return service.authorize(workflow_id, body.environment, body.authorized)


@router.post("/workflows/{workflow_id}/inspect", operation_id="inspect_graph")
def inspect_workflow_graph(service: WorkflowsDep, workflow_id: str, body: Graph) -> GraphInspection:
    issues, warnings = service.inspect(workflow_id, body)
    return GraphInspection(valid=len(issues) == 0, issues=issues, warnings=warnings)


@router.post("/workflows/{workflow_id}/fields", operation_id="list_available_fields")
def list_available_fields(
    service: WorkflowsDep, workflow_id: str, body: AvailableFieldsRequest
) -> AvailableFieldsResponse:
    service.get_workflow(workflow_id)
    wl_fields = service.available_watchlist_fields(body.graph)
    found = collect_available_fields(
        body.graph,
        body.node_id,
        port_id=body.port_id,
        query=body.query,
        field_index=body.field_index,
        watchlist_snapshot_fields=wl_fields,
    )
    return AvailableFieldsResponse(
        node_id=body.node_id,
        fields=tuple(
            AvailableField(
                namespace=f.namespace,
                field=f.field,
                label=f.label,
                display_label=f.display_label,
                category=f.category,
                unit=f.unit,
                expression_token=f.expression_token,
                source_node_id=f.source_node_id,
                source_label=f.source_label,
                disambiguate_source=f.disambiguate_source,
                supports_security_override=f.supports_security_override,
                description=f.description,
            )
            for f in found
        ),
    )


@router.get("/workflows/{workflow_id}/draft", operation_id="get_workflow_draft")
def get_workflow_draft(service: WorkflowsDep, workflow_id: str) -> WorkflowDraftState:
    return service.get_draft(workflow_id)


@router.put("/workflows/{workflow_id}/draft", operation_id="save_workflow_draft")
def save_workflow_draft(service: WorkflowsDep, workflow_id: str, body: SaveDraft) -> WorkflowDraft:
    return service.save_draft(workflow_id, body.base_revision_id, body.draft_version, body.graph)


@router.delete("/workflows/{workflow_id}/draft", operation_id="discard_workflow_draft")
def discard_workflow_draft(
    service: WorkflowsDep,
    workflow_id: str,
    draft_version: Annotated[int | None, Query(ge=1)] = None,
) -> WorkflowDraftState:
    return service.discard_draft(workflow_id, draft_version=draft_version)


@router.post("/workflows/{workflow_id}/revisions", operation_id="save_revision")
def save_revision(service: WorkflowsDep, workflow_id: str, body: SaveGraph) -> SavedRevision:
    return service.save(
        workflow_id,
        body.expected_revision_id,
        body.graph,
        draft_version=body.draft_version,
    )


@router.post("/workflows/{workflow_id}/revision-impact", operation_id="preview_revision_impact")
def preview_revision_impact(service: WorkflowsDep, workflow_id: str, body: SaveGraph) -> tuple[EntryImpact, ...]:
    return service.preview_impact(workflow_id, body.expected_revision_id, body.graph)


@router.get("/workflows/{workflow_id}/revisions/{revision_id}", operation_id="get_revision")
def get_revision(service: WorkflowsDep, workflow_id: str, revision_id: str) -> Revision:
    return service.get_revision(workflow_id, revision_id)


@router.get("/workflows/{workflow_id}/entries", operation_id="list_entries")
def list_entries(service: WorkflowsDep, workflow_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[EntryOverview]:
    return service.list_entries(workflow_id, offset, limit)


@router.get("/workflows/{workflow_id}/entries/{entry_id}/skips", operation_id="list_entry_skips")
def list_entry_skips(
    service: WorkflowsDep, workflow_id: str, entry_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[ScheduleSkip]:
    return service.list_skips(workflow_id, entry_id, offset, limit)


@router.post("/workflows/{workflow_id}/dry-run", operation_id="dry_run_workflow")
def dry_run_workflow(service: WorkflowsDep, workflow_id: str, body: DryRunRequest) -> DryRunResponse:
    sample_input = (
        DryRunEventInput(
            manual=body.event_sample.manual,
            sample_id=body.event_sample.sample_id,
            event_time=body.event_sample.event_time,
            watchlist_event=body.event_sample.watchlist_event,
            order_event=body.event_sample.order_event,
            unit_risk_event=body.event_sample.unit_risk_event,
        )
        if body.event_sample is not None
        else None
    )
    samples_map = {
        eid: DryRunEventInput(
            manual=s.manual,
            sample_id=s.sample_id,
            event_time=s.event_time,
            watchlist_event=s.watchlist_event,
            order_event=s.order_event,
            unit_risk_event=s.unit_risk_event,
        )
        for eid, s in body.event_samples.items()
    }
    return service.dry_run(
        workflow_id,
        body.graph,
        source_kind=body.source_kind,
        session_id=body.session_id,
        entry_id=body.entry_id,
        target_node_id=body.target_node_id,
        event_sample=sample_input,
        event_samples=samples_map,
    )


@router.post("/workflows/{workflow_id}/dry-run/reset", operation_id="reset_dry_run_session")
def reset_dry_run_session(service: WorkflowsDep, workflow_id: str, body: DryRunResetRequest) -> DryRunResetResult:
    return service.reset_dry_run_session(workflow_id, body.session_id)


@router.get("/workflows/{workflow_id}/entries/{entry_id}/event-samples", operation_id="list_event_samples")
def list_event_samples(
    service: WorkflowsDep,
    workflow_id: str,
    entry_id: str,
    event_type: EntryEventKind | None = None,
    watchlist_id: str | None = None,
    change: WatchlistEventChange | None = None,
    event_kind: OrderEventKind | None = None,
    scope: OrderEventScope | None = None,
    side: Side | None = None,
    unit_ids: Annotated[list[str] | None, Query()] = None,
    node_ids: Annotated[list[str] | None, Query()] = None,
    change_kind: UnitRiskEventChangeKind | None = None,
    only_when_overweight: bool | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> EventSamplesResponse:
    return service.list_event_samples(
        workflow_id,
        entry_id,
        event_type=event_type,
        watchlist_id=watchlist_id,
        change=change,
        event_kind=event_kind,
        scope=scope,
        side=side,
        unit_ids=tuple(unit_ids) if unit_ids is not None else None,
        node_ids=tuple(node_ids) if node_ids is not None else None,
        change_kind=change_kind,
        only_when_overweight=only_when_overweight,
        limit=limit,
    )


@router.get("/workflows/{workflow_id}/entries/{entry_id}/events", operation_id="list_entry_events")
def list_entry_events(
    service: WorkflowsDep,
    workflow_id: str,
    entry_id: str,
    status: EntryEventStatus | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[EntryEvent]:
    return service.list_entry_events(workflow_id, entry_id, status=status, offset=offset, limit=limit)


@router.post("/workflows/{workflow_id}/entries/{entry_id}/pause", operation_id="pause_entry")
def pause_entry(service: WorkflowsDep, workflow_id: str, entry_id: str) -> Entry:
    return service.control_entry(workflow_id, entry_id, "pause")


@router.post("/workflows/{workflow_id}/entries/{entry_id}/resume", operation_id="resume_entry")
def resume_entry(service: WorkflowsDep, workflow_id: str, entry_id: str) -> Entry:
    return service.control_entry(workflow_id, entry_id, "resume")


@router.put("/workflows/{workflow_id}/entries/{entry_id}/authorization", operation_id="set_entry_authorization")
def entry_authorization(service: WorkflowsDep, workflow_id: str, entry_id: str, body: Permission) -> Entry:
    return service.authorize_entry(workflow_id, entry_id, body.environment, body.authorized)


@router.post("/workflows/{workflow_id}/entries/{entry_id}/runs", operation_id="trigger_run")
def trigger_run(service: WorkflowsDep, workflow_id: str, entry_id: str, body: Trigger, key: Key) -> Run:
    return service.trigger(workflow_id, entry_id, body.revision_id, key)


@router.get("/workflows/{workflow_id}/runs", operation_id="list_runs")
def list_runs(service: WorkflowsDep, workflow_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[Run]:
    return service.list_runs(workflow_id, offset, limit)


@router.get("/runs", operation_id="list_all_runs")
def list_all_runs(
    service: WorkflowsDep,
    status: Literal["running", "succeeded", "partial", "failed", "timed_out", "interrupted"] | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Run]:
    return service.list_all_runs(status, offset, limit)


@router.get("/runs/{run_id}", operation_id="get_run")
def get_run(service: WorkflowsDep, run_id: str) -> Run:
    return service.get_run(run_id)


@router.get("/runs/{run_id}/results", operation_id="node_results")
def node_results(service: WorkflowsDep, run_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[NodeResult]:
    return service.results(run_id, offset, limit)


@router.get("/settings/retention", operation_id="get_retention_settings")
def get_retention_settings(service: WorkflowsDep) -> RetentionSettings:
    return service.get_retention_settings()


@router.put("/settings/retention", operation_id="set_retention_settings")
def set_retention_settings(service: WorkflowsDep, body: RetentionSettingsInput) -> RetentionSettings:
    return service.set_retention_settings(body.detail_retention_days)


@router.get("/runs/{run_id}/trace", operation_id="trace_run_stock")
def trace_run_stock(
    service: WorkflowsDep,
    run_id: str,
    query: Annotated[str, Query(min_length=1, description="按证券代码或证券简称检索")],
) -> RunStockTrace:
    return service.trace_run_stock(run_id, query)


@router.get("/runs/{run_id}/member-trace", operation_id="member_trace")
def member_trace(
    service: WorkflowsDep,
    run_id: str,
    market: Literal["SH", "SZ"],
    code: str,
    unit_id: str | None = None,
) -> MemberTrace:
    """
    按原修订与持久化出口结果反查单个成员在该轮次中的实际流转路径、经过连线与逐节点判断树，不触发行情读取或历史重算。
    """
    sec = Security(market, code)
    subject = PositionKey(unit_id, sec) if unit_id else sec
    return service.member_trace(run_id, subject)


@router.get("/runs/{run_id}/nodes/{node_id}/ports/{port_id}", operation_id="port_result")
def port_result(service: WorkflowsDep, run_id: str, node_id: str, port_id: str) -> PortResult:
    return service.port_result(run_id, node_id, port_id)


@router.get("/runs/{run_id}/nodes/{node_id}/ports/{port_id}/members", operation_id="port_members")
def port_members(
    service: WorkflowsDep, run_id: str, node_id: str, port_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[Member]:
    return service.port_members(run_id, node_id, port_id, offset, limit)


@router.get("/runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members", operation_id="port_skipped_members")
def port_skipped_members(
    service: WorkflowsDep, run_id: str, node_id: str, port_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[Member]:
    return service.port_members(run_id, node_id, port_id, offset, limit, skipped=True)
