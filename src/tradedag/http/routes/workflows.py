"""
工作流定义、草稿、修订、试运行、字段目录、节点目录及运行轮次追溯 HTTP 路由。
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from tradedag_sdk.types import PositionKey, Security, Side

from tradedag.http.core import Key
from tradedag.http.forms import (
    AvailableField,
    AvailableFieldsRequest,
    AvailableFieldsResponse,
    DryRunRequest,
    DryRunResetRequest,
    FieldCatalogResponse,
    GraphInspection,
    Name,
    NodeType,
    Permission,
    RetentionSettingsInput,
    SaveDraft,
    SaveGraph,
    Trigger,
)
from tradedag.kernel.types import EntryImpact, Page, SortOrder
from tradedag.workflow.environments.dry_run import DryRunEventInput
from tradedag.workflow.fields import collect_available_fields, field_catalog_payload, node_types_catalog
from tradedag.workflow.models import (
    DryRunResetResult,
    DryRunResponse,
    Entry,
    EntryEvent,
    EntryEventKind,
    EntryEventStatus,
    EntryOverview,
    EventSamplesResponse,
    Graph,
    Member,
    MemberTrace,
    NodeResult,
    OrderEventKind,
    OrderEventScope,
    PortResult,
    RetentionSettings,
    Revision,
    Run,
    RunStockTrace,
    SavedRevision,
    ScheduleSkip,
    WatchlistEventChange,
    Workflow,
    WorkflowDraft,
    WorkflowDraftState,
)
from tradedag.workflow.service import WorkflowService

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]


async def _workflows(request: Request) -> WorkflowService:
    return request.app.state.workflows


type WorkflowsDep = Annotated[WorkflowService, Depends(_workflows)]

router = APIRouter(prefix="/api/workbench", tags=["P04"])


@router.get("/field-catalog", operation_id="field_catalog")
def field_catalog() -> FieldCatalogResponse:
    """
    导出业务字段目录、公式语言、变更主题、基础规则及节点目录和模板负载。
    """
    return FieldCatalogResponse.model_validate(field_catalog_payload())


@router.get("/node-types", operation_id="node_types")
def node_types() -> tuple[NodeType, ...]:
    """
    导出工作流画布支持的全部节点类型及其默认端口和配置模板。
    """
    return tuple(NodeType.model_validate(item) for item in node_types_catalog())


@router.get("/workflows", operation_id="list_workflows")
def list_workflows(service: WorkflowsDep, offset: Offset = 0, limit: Limit = 50) -> Page[Workflow]:
    """
    分页列出全部工作流摘要。
    """
    return service.list_workflows(offset, limit)


@router.post("/workflows", operation_id="create_workflow")
def create_workflow(service: WorkflowsDep, body: Name) -> Workflow:
    """
    创建空白工作流。
    """
    return service.create(body.name)


@router.get("/workflows/{workflow_id}", operation_id="get_workflow")
def get_workflow(service: WorkflowsDep, workflow_id: str) -> Workflow:
    """
    查询指定工作流详情。
    """
    return service.get_workflow(workflow_id)


@router.patch("/workflows/{workflow_id}", operation_id="rename_workflow")
def rename_workflow(service: WorkflowsDep, workflow_id: str, body: Name) -> Workflow:
    """
    重命名指定工作流。
    """
    return service.rename(workflow_id, body.name)


@router.post("/workflows/{workflow_id}/copy", operation_id="copy_workflow")
def copy_workflow(service: WorkflowsDep, workflow_id: str, body: Name) -> Workflow:
    """
    复制指定工作流及其当前修订图。
    """
    return service.copy(workflow_id, body.name)


def _register_control(action: Literal["archive", "restore", "pause", "resume"]) -> None:
    @router.post("/workflows/{workflow_id}/" + action, operation_id=f"{action}_workflow")
    def control(service: WorkflowsDep, workflow_id: str) -> Workflow:
        return service.control(workflow_id, action)


for _action in ("archive", "restore", "pause", "resume"):
    _register_control(_action)


@router.put("/workflows/{workflow_id}/authorization", operation_id="set_authorization")
def authorization(service: WorkflowsDep, workflow_id: str, body: Permission) -> Workflow:
    """
    设置工作流在实盘或模拟环境的交易授权状态。
    """
    return service.authorize(workflow_id, body.environment, body.authorized)


@router.post("/workflows/{workflow_id}/inspect", operation_id="inspect_graph")
def inspect_workflow_graph(service: WorkflowsDep, workflow_id: str, body: Graph) -> GraphInspection:
    """
    静态校验工作流图的拓扑结构、引用与诊断告警。
    """
    issues, warnings = service.inspect(workflow_id, body)
    return GraphInspection(valid=len(issues) == 0, issues=issues, warnings=warnings)


@router.post("/workflows/{workflow_id}/fields", operation_id="list_available_fields")
def list_available_fields(
    service: WorkflowsDep, workflow_id: str, body: AvailableFieldsRequest
) -> AvailableFieldsResponse:
    """
    返回画布指定节点或输入端口当前可达的全部上游字段目录。
    """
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
    """
    读取指定工作流当前的服务器草稿状态。
    """
    return service.get_draft(workflow_id)


@router.put("/workflows/{workflow_id}/draft", operation_id="save_workflow_draft")
def save_workflow_draft(service: WorkflowsDep, workflow_id: str, body: SaveDraft) -> WorkflowDraft:
    """
    保存工作流服务器草稿并校验乐观版本。
    """
    return service.save_draft(workflow_id, body.base_revision_id, body.draft_version, body.graph)


@router.delete("/workflows/{workflow_id}/draft", operation_id="discard_workflow_draft")
def discard_workflow_draft(
    service: WorkflowsDep,
    workflow_id: str,
    draft_version: Annotated[int | None, Query(ge=1)] = None,
) -> WorkflowDraftState:
    """
    丢弃指定工作流当前未发布的服务器草稿。
    """
    return service.discard_draft(workflow_id, draft_version=draft_version)


@router.post("/workflows/{workflow_id}/revisions", operation_id="save_revision")
def save_revision(service: WorkflowsDep, workflow_id: str, body: SaveGraph) -> SavedRevision:
    """
    校验并发布新的工作流修订版本。
    """
    return service.save(
        workflow_id,
        body.expected_revision_id,
        body.graph,
        draft_version=body.draft_version,
    )


@router.post("/workflows/{workflow_id}/revision-impact", operation_id="preview_revision_impact")
def preview_revision_impact(service: WorkflowsDep, workflow_id: str, body: SaveGraph) -> tuple[EntryImpact, ...]:
    """
    预估新修订发布对工作流现有入口的影响。
    """
    return service.preview_impact(workflow_id, body.expected_revision_id, body.graph)


@router.get("/workflows/{workflow_id}/revisions/{revision_id}", operation_id="get_revision")
def get_revision(service: WorkflowsDep, workflow_id: str, revision_id: str) -> Revision:
    """
    查询指定工作流修订的完整画布图。
    """
    return service.get_revision(workflow_id, revision_id)


@router.get("/workflows/{workflow_id}/entries", operation_id="list_entries")
def list_entries(service: WorkflowsDep, workflow_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[EntryOverview]:
    """
    分页查询工作流全部触发入口概览。
    """
    return service.list_entries(workflow_id, offset, limit)


@router.get("/workflows/{workflow_id}/entries/{entry_id}/skips", operation_id="list_entry_skips")
def list_entry_skips(
    service: WorkflowsDep,
    workflow_id: str,
    entry_id: str,
    order: SortOrder = "desc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[ScheduleSkip]:
    """
    分页查询指定触发入口的历史调度跳过记录。
    """
    return service.list_skips(workflow_id, entry_id, offset, limit, order=order)


@router.post("/workflows/{workflow_id}/dry-run", operation_id="dry_run_workflow")
def dry_run_workflow(service: WorkflowsDep, workflow_id: str, body: DryRunRequest) -> DryRunResponse:
    """
    在隔离会话中对草稿或修订图执行一次实时试运行，不产生任何真实写库或下单副作用。
    """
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
    """
    重置指定工作流试运行会话的条件历史与状态。
    """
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
    """
    列出可供事件触发入口试运行复用的真实历史事件样本。
    """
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
    """
    分页查询指定事件入口的派发记录。
    """
    return service.list_entry_events(workflow_id, entry_id, status=status, offset=offset, limit=limit)


@router.post("/workflows/{workflow_id}/entries/{entry_id}/pause", operation_id="pause_entry")
def pause_entry(service: WorkflowsDep, workflow_id: str, entry_id: str) -> Entry:
    """
    暂停指定触发入口。
    """
    return service.control_entry(workflow_id, entry_id, "pause")


@router.post("/workflows/{workflow_id}/entries/{entry_id}/resume", operation_id="resume_entry")
def resume_entry(service: WorkflowsDep, workflow_id: str, entry_id: str) -> Entry:
    """
    恢复指定触发入口。
    """
    return service.control_entry(workflow_id, entry_id, "resume")


@router.put("/workflows/{workflow_id}/entries/{entry_id}/authorization", operation_id="set_entry_authorization")
def entry_authorization(service: WorkflowsDep, workflow_id: str, entry_id: str, body: Permission) -> Entry:
    """
    设置指定触发入口在实盘或模拟环境的交易授权。
    """
    return service.authorize_entry(workflow_id, entry_id, body.environment, body.authorized)


@router.post("/workflows/{workflow_id}/entries/{entry_id}/runs", operation_id="trigger_run")
def trigger_run(service: WorkflowsDep, workflow_id: str, entry_id: str, body: Trigger, key: Key) -> Run:
    """
    按幂等键手工触发指定工作流入口执行一次完整轮次。
    """
    return service.trigger(workflow_id, entry_id, body.revision_id, key)


@router.get("/workflows/{workflow_id}/runs", operation_id="list_runs")
def list_runs(
    service: WorkflowsDep,
    workflow_id: str,
    order: SortOrder = "desc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Run]:
    """
    分页查询指定工作流的历史运行轮次。
    """
    return service.list_runs(workflow_id, offset, limit, order=order)


@router.get("/runs", operation_id="list_all_runs")
def list_all_runs(
    service: WorkflowsDep,
    status: Literal["running", "succeeded", "partial", "failed", "timed_out", "interrupted"] | None = None,
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Run]:
    """
    分页查询全工作台历史运行轮次，支持按轮次状态过滤。
    """
    return service.list_all_runs(status, offset, limit)


@router.get("/runs/{run_id}", operation_id="get_run")
def get_run(service: WorkflowsDep, run_id: str) -> Run:
    """
    查询单个运行轮次摘要。
    """
    return service.get_run(run_id)


@router.get("/runs/{run_id}/results", operation_id="node_results")
def node_results(service: WorkflowsDep, run_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[NodeResult]:
    """
    分页查询单个运行轮次内各节点的执行结果摘要。
    """
    return service.results(run_id, offset, limit)


@router.get("/settings/retention", operation_id="get_retention_settings")
def get_retention_settings(service: WorkflowsDep) -> RetentionSettings:
    """
    查询运行轮次逐股明细的保留天数设置。
    """
    return service.get_retention_settings()


@router.put("/settings/retention", operation_id="set_retention_settings")
def set_retention_settings(service: WorkflowsDep, body: RetentionSettingsInput) -> RetentionSettings:
    """
    更新运行轮次逐股明细保留天数设置。
    """
    return service.set_retention_settings(body.detail_retention_days)


@router.get("/runs/{run_id}/trace", operation_id="trace_run_stock")
def trace_run_stock(
    service: WorkflowsDep,
    run_id: str,
    query: Annotated[str, Query(min_length=1, description="按证券代码或证券简称检索")],
) -> RunStockTrace:
    """
    在指定运行轮次内按证券代码或简称检索流向路径与交易决策证据。
    """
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
    """
    查询单个运行轮次内指定节点输出端口的交付统计。
    """
    return service.port_result(run_id, node_id, port_id)


@router.get("/runs/{run_id}/nodes/{node_id}/ports/{port_id}/members", operation_id="port_members")
def port_members(
    service: WorkflowsDep,
    run_id: str,
    node_id: str,
    port_id: str,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    """
    分页查询指定节点输出端口交付的有效成员列表。
    """
    return service.port_members(run_id, node_id, port_id, offset, limit, order=order)


@router.get("/runs/{run_id}/nodes/{node_id}/ports/{port_id}/skipped-members", operation_id="port_skipped_members")
def port_skipped_members(
    service: WorkflowsDep,
    run_id: str,
    node_id: str,
    port_id: str,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[Member]:
    """
    分页查询指定节点输出端口不可计算的跳过成员列表。
    """
    return service.port_members(run_id, node_id, port_id, offset, limit, order=order, skipped=True)


__all__ = ["field_catalog", "node_types", "router"]
