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
    Name,
    NodeType,
    Permission,
    RetentionSettingsInput,
    SaveDraft,
    SaveGraph,
    Trigger,
    Validation,
)
from api.http import Key
from contracts.common import EntryImpact, Page, PositionKey, Security, Side
from contracts.dry_run import DryRunResetResult, DryRunResponse, EventSamplesResponse
from contracts.formulas import ConstantValue
from contracts.trace import RunStockTrace
from contracts.workflows import (
    CancelNode,
    ComputeNode,
    ConditionGroup,
    DailySchedule,
    Entry,
    EntryEvent,
    EntryEventKind,
    EntryEventStatus,
    EntryOverview,
    Graph,
    IntervalSchedule,
    ManualSchedule,
    Member,
    MemberTrace,
    NodeConfig,
    NodeResult,
    OpenOrdersNode,
    OrderEventKind,
    OrderEventSchedule,
    OrderEventScope,
    PortResult,
    PositionsNode,
    Pricing,
    RetentionSettings,
    Revision,
    RouteNode,
    RouteRule,
    Run,
    SavedRevision,
    ScheduleSkip,
    ScheduleWindow,
    SecuritiesNode,
    SetNode,
    SortNode,
    SourceNode,
    TakeNode,
    TradeNode,
    TradeRule,
    TradeSizing,
    TriggerNode,
    WatchlistEventChange,
    WatchlistEventSchedule,
    WatchlistNode,
    WatchlistWriteNode,
    Workflow,
    WorkflowDraft,
    WorkflowDraftState,
    default_trade_pricing,
    node_ports,
)
from factors.language import language_catalog
from scheduler.dry_run import DryRunEventInput
from scheduler.fields import collect_available_fields, static_field_catalog
from scheduler.service import WorkflowService

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]


async def _workflows(request: Request) -> WorkflowService:
    return request.app.state.workflows


type WorkflowsDep = Annotated[WorkflowService, Depends(_workflows)]

router = APIRouter(prefix="/api/workbench", tags=["P04"])


@router.get("/field-catalog", operation_id="field_catalog")
def field_catalog() -> FieldCatalogResponse:
    return FieldCatalogResponse.model_validate({"fields": static_field_catalog(), "language": language_catalog()})


@router.get("/node-types", operation_id="node_types")
def node_types() -> tuple[NodeType, ...]:
    stocks = ("stocks",)
    rule = TradeRule(0, Pricing("previous_close"))
    samples: tuple[
        tuple[str, str, Literal["trigger", "fetch", "process", "action"], tuple[str, ...], NodeConfig, str | None], ...
    ] = (
        ("trigger", "手动", "trigger", (), TriggerNode("trigger", "手动入口", ManualSchedule("manual")), "manual"),
        (
            "trigger",
            "定时",
            "trigger",
            (),
            TriggerNode("trigger", "定时入口", DailySchedule("daily", ("09:30:00",))),
            "daily",
        ),
        (
            "trigger",
            "间隔",
            "trigger",
            (),
            TriggerNode(
                "trigger",
                "间隔入口",
                IntervalSchedule(
                    "interval",
                    30,
                    (ScheduleWindow("09:30:00", "11:30:00"), ScheduleWindow("13:00:00", "15:00:00")),
                ),
            ),
            "interval",
        ),
        (
            "trigger",
            "股票池变化",
            "trigger",
            (),
            TriggerNode("trigger", "股票池变化入口", WatchlistEventSchedule("watchlist_event", "", "joined")),
            "watchlist_event",
        ),
        (
            "trigger",
            "委托事件",
            "trigger",
            (),
            TriggerNode("trigger", "委托事件入口", OrderEventSchedule("order_event", "each_fill")),
            "order_event",
        ),
        ("source", "选股来源", "fetch", (), SourceNode("source", "", ""), None),
        ("watchlist", "股票池", "fetch", (), WatchlistNode("watchlist", ""), None),
        ("positions", "读取持仓", "fetch", (), PositionsNode("positions", ()), None),
        ("open_orders", "在途委托", "fetch", (), OpenOrdersNode("open_orders", (), None, "current_workflow"), None),
        ("securities", "指定股票", "fetch", (), SecuritiesNode("securities", ()), None),
        (
            "route",
            "条件分流",
            "process",
            stocks,
            RouteNode("route", (RouteRule("rule-1", "满足", ConditionGroup("all", ())),), match_mode="exclusive"),
            None,
        ),
        ("compute", "计算", "process", stocks, ComputeNode("compute", ()), None),
        ("set", "集合运算", "process", stocks, SetNode("set", "union"), None),
        ("sort", "排序", "process", stocks, SortNode("sort", "single", ()), None),
        ("take", "截取", "process", stocks, TakeNode("take", 5), None),
        ("watchlist_write", "写入股票池", "action", stocks, WatchlistWriteNode("watchlist_write", "", "add"), None),
        (
            "trade",
            "买入",
            "action",
            stocks,
            TradeNode(
                "trade", "buy", "fixed", (), TradeSizing("fixed_shares", value=ConstantValue(100.0, "shares")), rule
            ),
            "buy",
        ),
        (
            "trade",
            "卖出",
            "action",
            stocks,
            TradeNode("trade", "sell", "inherit", (), TradeSizing("all"), rule),
            "sell",
        ),
        (
            "trade",
            "调仓",
            "action",
            stocks,
            TradeNode(
                "trade",
                "rebalance",
                "fixed",
                (),
                TradeSizing("target_shares", value=ConstantValue(100.0, "shares")),
                TradeRule(0, default_trade_pricing("rebalance")),
            ),
            "rebalance",
        ),
        (
            "cancel",
            "撤单",
            "action",
            stocks,
            CancelNode("cancel", "inherit", (), None, "current_workflow"),
            None,
        ),
    )
    return tuple(
        NodeType(kind=k, name=n, category=cat, input_types=ins, ports=node_ports(cfg), preset=preset)
        for k, n, cat, ins, cfg, preset in samples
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


@router.post("/workflows/{workflow_id}/validate", operation_id="validate_graph")
def validate_graph(service: WorkflowsDep, workflow_id: str, body: Graph) -> Validation:
    warnings = service.validate(workflow_id, body)
    return Validation(valid=True, warnings=warnings)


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


@router.get("/results/{result_id}/members", operation_id="result_members")
def result_members(
    service: WorkflowsDep,
    result_id: str,
    offset: Offset = 0,
    limit: Limit = 50,
    port_id: str | None = None,
) -> Page[Member]:
    return service.members(result_id, offset, limit, port_id=port_id)


@router.get("/results/{result_id}/skipped-members", operation_id="skipped_members")
def skipped_members(
    service: WorkflowsDep,
    result_id: str,
    offset: Offset = 0,
    limit: Limit = 50,
    port_id: str | None = None,
) -> Page[Member]:
    return service.members(result_id, offset, limit, port_id=port_id, skipped=True)
