"""
P04 管理操作。宿主注册返回的路由并统一将业务拒绝及请求校验错误映射为 Problem。
"""

from typing import Annotated, Literal

from fastapi import APIRouter, Header, Query

from contracts.common import EntryImpact, Page
from contracts.workflows import (
    Entry,
    EntryOverview,
    Graph,
    Member,
    NodeResult,
    Revision,
    Run,
    SavedRevision,
    ScheduleSkip,
    Workflow,
)
from management.workbench_api import SaveGraph
from management.workbench_forms import Name, NodeType, Permission, Trigger, Validation
from scheduler.service import WorkflowService

type Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1)]
type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]


def router(service: WorkflowService) -> APIRouter:
    """
    提供已含 /api/workbench 前缀的 P04 路由，安装时不启动调度或连接外部服务。
    """
    api = APIRouter(prefix="/api/workbench", tags=["P04"])

    @api.get("/node-types", operation_id="node_types")
    def node_types() -> tuple[NodeType, ...]:
        both = ("candidate", "position")
        return tuple(
            NodeType(kind=k, name=n, input_types=ins)
            for k, n, ins in (
                ("trigger", "触发入口", ()),
                ("source", "选股来源", ()),
                ("positions", "读取持仓", ()),
                ("filter", "筛选", both),
                ("set", "集合运算", both),
                ("sort", "排序", both),
                ("take", "截取", both),
                ("buy", "买入", ("candidate",)),
                ("sell", "卖出", ("position",)),
            )
        )

    @api.get("/workflows", operation_id="list_workflows")
    def list_workflows(offset: Offset = 0, limit: Limit = 50) -> Page[Workflow]:
        return service.list_workflows(offset, limit)

    @api.post("/workflows", operation_id="create_workflow")
    def create_workflow(body: Name, key: Key) -> Workflow:
        return service.create(body.name, key)

    @api.get("/workflows/{workflow_id}", operation_id="get_workflow")
    def get_workflow(workflow_id: str) -> Workflow:
        return service.get_workflow(workflow_id)

    @api.patch("/workflows/{workflow_id}", operation_id="rename_workflow")
    def rename_workflow(workflow_id: str, body: Name, key: Key) -> Workflow:
        return service.control(workflow_id, "rename", key, body.name)

    @api.post("/workflows/{workflow_id}/copy", operation_id="copy_workflow")
    def copy_workflow(workflow_id: str, body: Name, key: Key) -> Workflow:
        return service.copy(workflow_id, body.name, key)

    def register(action: Literal["archive", "restore", "pause", "resume"]) -> None:
        @api.post("/workflows/{workflow_id}/" + action, operation_id=f"{action}_workflow")
        def control(workflow_id: str, key: Key) -> Workflow:
            return service.control(workflow_id, action, key)

    for action in ("archive", "restore", "pause", "resume"):
        register(action)

    @api.put("/workflows/{workflow_id}/authorization", operation_id="set_authorization")
    def authorization(workflow_id: str, body: Permission, key: Key) -> Workflow:
        return service.control(workflow_id, "authorization", key, body.authorized)

    @api.post("/workflows/{workflow_id}/validate", operation_id="validate_graph")
    def validate_graph(workflow_id: str, body: Graph, key: Key) -> Validation:
        service.validate(workflow_id, body)
        return Validation(valid=True)

    @api.post("/workflows/{workflow_id}/revisions", operation_id="save_revision")
    def save_revision(workflow_id: str, body: SaveGraph, key: Key) -> SavedRevision:
        return service.save(workflow_id, body.expected_revision_id, body.graph, key)

    @api.post("/workflows/{workflow_id}/revision-impact", operation_id="preview_revision_impact")
    def preview_revision_impact(workflow_id: str, body: SaveGraph, key: Key) -> tuple[EntryImpact, ...]:
        return service.preview_impact(workflow_id, body.expected_revision_id, body.graph)

    @api.get("/workflows/{workflow_id}/revisions/{revision_id}", operation_id="get_revision")
    def get_revision(workflow_id: str, revision_id: str) -> Revision:
        return service.get_revision(workflow_id, revision_id)

    @api.get("/workflows/{workflow_id}/entries", operation_id="list_entries")
    def list_entries(workflow_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[EntryOverview]:
        return service.list_entries(workflow_id, offset, limit)

    @api.get("/workflows/{workflow_id}/entries/{entry_id}/skips", operation_id="list_entry_skips")
    def list_entry_skips(workflow_id: str, entry_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[ScheduleSkip]:
        return service.list_skips(workflow_id, entry_id, offset, limit)

    @api.post("/workflows/{workflow_id}/entries/{entry_id}/pause", operation_id="pause_entry")
    def pause_entry(workflow_id: str, entry_id: str, key: Key) -> Entry:
        return service.control_entry(workflow_id, entry_id, "pause", key)

    @api.post("/workflows/{workflow_id}/entries/{entry_id}/resume", operation_id="resume_entry")
    def resume_entry(workflow_id: str, entry_id: str, key: Key) -> Entry:
        return service.control_entry(workflow_id, entry_id, "resume", key)

    @api.put("/workflows/{workflow_id}/entries/{entry_id}/authorization", operation_id="set_entry_authorization")
    def entry_authorization(workflow_id: str, entry_id: str, body: Permission, key: Key) -> Entry:
        return service.authorize_entry(workflow_id, entry_id, body.authorized, key)

    @api.post("/workflows/{workflow_id}/entries/{entry_id}/runs", operation_id="trigger_run")
    def trigger_run(workflow_id: str, entry_id: str, body: Trigger, key: Key) -> Run:
        return service.trigger(workflow_id, entry_id, body.revision_id, key)

    @api.get("/workflows/{workflow_id}/runs", operation_id="list_runs")
    def list_runs(workflow_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[Run]:
        return service.list_runs(workflow_id, offset, limit)

    @api.get("/runs", operation_id="list_all_runs")
    def list_all_runs(
        status: Literal["running", "succeeded", "partial", "failed", "timed_out", "interrupted"] | None = None,
        offset: Offset = 0,
        limit: Limit = 50,
    ) -> Page[Run]:
        return service.list_all_runs(status, offset, limit)

    @api.get("/runs/{run_id}", operation_id="get_run")
    def get_run(run_id: str) -> Run:
        return service.get_run(run_id)

    @api.get("/runs/{run_id}/results", operation_id="node_results")
    def node_results(run_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[NodeResult]:
        return service.results(run_id, offset, limit)

    @api.get("/results/{result_id}/rejected-members", operation_id="rejected_members")
    def rejected_members(result_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[Member]:
        return service.members(result_id, offset, limit, rejected=True)

    @api.get("/results/{result_id}/members", operation_id="result_members")
    def result_members(result_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[Member]:
        return service.members(result_id, offset, limit)

    @api.get("/results/{result_id}/skipped-members", operation_id="skipped_members")
    def skipped_members(result_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[Member]:
        return service.members(result_id, offset, limit, skipped=True)

    return api
