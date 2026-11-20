"""
整图与配置管理路由，只调用工作流服务。
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field

from app.workbench import WorkbenchRuntime
from contracts.workbench import Workflow
from contracts.workflow_graph import GraphIssue, WorkflowGraph


def graph_request_issues(exc: RequestValidationError) -> list[GraphIssue]:
    """
    将请求形状错误映射到稳定图身份，不回显输入值或底层异常。
    """
    issues = []
    body = exc.body if isinstance(exc.body, dict) else {}
    graph = body.get("graph", {})
    for error in exc.errors():
        location = list(error["loc"])
        if location[:2] != ["body", "graph"]:
            continue
        node_id = edge_id = None
        if len(location) > 3 and isinstance(graph, dict):
            collection, index = location[2:4]
            items = graph.get(collection, [])
            if (
                isinstance(items, list)
                and isinstance(index, int)
                and index < len(items)
                and isinstance(items[index], dict)
            ):
                identity = items[index].get("node_id" if collection == "nodes" else "edge_id")
                try:
                    parsed = UUID(str(identity))
                except ValueError:
                    pass
                else:
                    location[3] = str(parsed)
                    if collection == "nodes":
                        node_id = parsed
                    elif collection == "edges":
                        edge_id = parsed
        issues.append(
            GraphIssue(
                field=".".join(str(part) for part in location[1:]),
                message="字段缺失或值无效，请检查类型、范围与必要配置。",
                node_id=node_id,
                edge_id=edge_id,
            )
        )
    return issues


class SaveGraph(BaseModel):
    """
    整图一次提交，携带编辑基准修订。
    """

    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1, description="编辑依据的已保存修订")
    graph: WorkflowGraph = Field(description="完整节点、配置与连线")


class RevisionCommand(BaseModel):
    """
    配置管理命令须使用当前修订。
    """

    model_config = ConfigDict(extra="forbid")
    expected_revision: int = Field(ge=1, description="操作依据的当前修订")


class CopyWorkflow(RevisionCommand):
    """
    复制请求可安全重试，不继承提交授权。
    """

    name: str = Field(min_length=1, max_length=100, description="新工作流名称")
    request_id: UUID = Field(description="复制请求的稳定身份")


def workflow_graph_router(runtime: WorkbenchRuntime) -> APIRouter:
    """
    绑定同一新生命周期的工作流管理接口。
    """
    router = APIRouter(prefix="/api/workflows")

    @router.put("/{workflow_id}/graph", response_model=Workflow)
    def save_graph(workflow_id: UUID, request: SaveGraph) -> Workflow:
        assert runtime.workflows is not None
        try:
            return runtime.workflows.save_graph(workflow_id, request.graph, request.expected_revision)
        except KeyError:
            raise HTTPException(404, "工作流不存在。") from None

    @router.get("/{workflow_id}/revisions/{revision}", response_model=Workflow)
    def get_revision(workflow_id: UUID, revision: int) -> Workflow:
        assert runtime.workflows is not None
        result = runtime.workflows.revision(workflow_id, revision)
        if result is None:
            raise HTTPException(404, "工作流修订不存在。")
        return result

    @router.post("/{workflow_id}/copy", response_model=Workflow, status_code=201)
    def copy_workflow(workflow_id: UUID, request: CopyWorkflow) -> Workflow:
        assert runtime.workflows is not None
        try:
            return runtime.workflows.copy(workflow_id, request.name, request.expected_revision, request.request_id)
        except KeyError:
            raise HTTPException(404, "工作流不存在。") from None

    @router.post("/{workflow_id}/archive", response_model=Workflow)
    def archive(workflow_id: UUID, request: RevisionCommand) -> Workflow:
        return change_archive(workflow_id, request, True)

    @router.post("/{workflow_id}/restore", response_model=Workflow)
    def restore(workflow_id: UUID, request: RevisionCommand) -> Workflow:
        return change_archive(workflow_id, request, False)

    def change_archive(workflow_id: UUID, request: RevisionCommand, archived: bool) -> Workflow:
        assert runtime.workflows is not None
        try:
            return runtime.workflows.set_archived(workflow_id, archived, request.expected_revision)
        except KeyError:
            raise HTTPException(404, "工作流不存在。") from None

    return router
