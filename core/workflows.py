"""
交易工作流命令与查询；不驱动旧 Core，也不在数据库事务中访问外部资源。
"""

from uuid import UUID, uuid4

from contracts.common import Clock
from contracts.errors import ContractViolation, RequestConflict
from contracts.workbench import RevisionConflict, Workflow, WorkflowPage, WorkflowRevisionIdentity
from contracts.workflow_graph import GraphInvalid, GraphIssue, WorkflowGraph
from core.workflow_graph import validate_graph
from storage.trading_units import TradingUnitRepository
from storage.workbench import WorkbenchStore, WorkflowRepository


class WorkflowService:
    """
    独立拥有工作流与修订，管理 API 和后续调度共同使用此服务。
    """

    def __init__(self, store: WorkbenchStore, clock: Clock) -> None:
        self.store = store
        self.clock = clock

    def create(self, name: str, request_id: UUID) -> Workflow:
        """
        创建暂停且关闭提交授权的工作流，并原子保存首次修订。
        """
        name = self._name(name)
        now = self.clock.now()
        workflow = Workflow(workflow_id=uuid4(), revision=1, name=name, created_at=now, updated_at=now)
        with self.store.transaction() as unit:
            existing = unit.workflows.created_by(request_id)
            if existing is not None:
                if existing.name != name or existing.copied_from is not None:
                    raise RequestConflict("新建请求身份已用于其他名称。")
                return existing
            unit.workflows.insert(workflow, request_id)
            unit.commit()
        return workflow

    def rename(self, workflow_id: UUID, name: str, expected_revision: int) -> Workflow:
        """
        命名保存新修订，不改变暂停或提交授权；旧页面不能覆盖新修订。
        """
        name = self._name(name)
        with self.store.transaction() as unit:
            workflow = unit.workflows.get(workflow_id)
            if workflow is None:
                raise KeyError(workflow_id)
            if workflow.revision != expected_revision:
                self._conflict(unit.workflows, workflow, expected_revision)
            workflow = workflow.model_copy(
                update={"name": name, "revision": workflow.revision + 1, "updated_at": self.clock.now()}
            )
            unit.workflows.save(workflow)
            unit.commit()
            return workflow

    def save_graph(self, workflow_id: UUID, graph: WorkflowGraph, expected_revision: int) -> Workflow:
        """
        原子保存整图新修订，不改变运行及提交授权。
        """
        validate_graph(graph)
        with self.store.transaction() as unit:
            workflow = unit.workflows.get(workflow_id)
            if workflow is None:
                raise KeyError(workflow_id)
            if workflow.revision != expected_revision:
                self._conflict(unit.workflows, workflow, expected_revision)
            if workflow.archived:
                raise ContractViolation("归档工作流须先恢复才能编辑整图。", fields=("archived",))
            saved = workflow.model_copy(
                update={"graph": graph, "revision": workflow.revision + 1, "updated_at": self.clock.now()}
            )
            self._replace_unit_references(TradingUnitRepository(unit.connection), saved)
            unit.workflows.save(saved)
            unit.commit()
            return saved

    @staticmethod
    def _replace_unit_references(repository: TradingUnitRepository, workflow: Workflow) -> None:
        # 与图修订共用写事务，归档只解除图引用，不释放原单预占。
        identities = sorted(workflow.graph.referenced_unit_ids()) if not workflow.archived else []
        unavailable = {
            identity for identity in identities if (unit := repository.get(identity)) is None or unit.archived
        }
        if unavailable:
            issues = []
            for node in workflow.graph.nodes:
                if node.kind == "holdings" and unavailable.intersection(node.config.unit_ids):
                    field = "unit_ids"
                elif node.kind == "buy" and node.config.unit_id in unavailable:
                    field = "unit_id"
                else:
                    continue
                issues.append(
                    GraphIssue(
                        field=f"graph.nodes.{node.node_id}.config.{field}",
                        node_id=node.node_id,
                        message="引用的交易单元不存在或已归档，请重新选择。",
                    )
                )
            raise GraphInvalid(issues)
        repository.replace_references(workflow.workflow_id, identities)

    @staticmethod
    def _conflict(repository: WorkflowRepository, current: Workflow, expected: int) -> None:
        previous = repository.revision(current.workflow_id, expected)
        fields = ["expected_revision"]
        if previous is not None:
            if previous.name != current.name:
                fields.append("name")
            if previous.archived != current.archived:
                fields.append("archived")
            for collection, identity in (("nodes", "node_id"), ("edges", "edge_id")):
                before = {getattr(item, identity): item for item in getattr(previous.graph, collection)}
                after = {getattr(item, identity): item for item in getattr(current.graph, collection)}
                fields.extend(
                    f"graph.{collection}.{key}"
                    for key in before.keys() | after.keys()
                    if before.get(key) != after.get(key)
                )
        raise RevisionConflict(expected, current.revision, tuple(sorted(fields)))

    def copy(self, workflow_id: UUID, name: str, expected_revision: int, request_id: UUID) -> Workflow:
        """
        从指定当前修订复制独立图身份，默认暂停且关闭提交授权；重试复用新建身份。
        """
        name = self._name(name)
        origin = WorkflowRevisionIdentity(workflow_id, expected_revision)
        with self.store.transaction() as unit:
            existing = unit.workflows.created_by(request_id)
            if existing is not None:
                if existing.name != name or existing.copied_from != origin:
                    raise RequestConflict("复制请求身份已用于其他内容。")
                return existing
            original = unit.workflows.get(workflow_id)
            if original is None:
                raise KeyError(workflow_id)
            if original.revision != expected_revision:
                self._conflict(unit.workflows, original, expected_revision)
            graph = original.graph.model_dump(mode="json")
            identities = {node["node_id"]: str(uuid4()) for node in graph["nodes"]}
            for node in graph["nodes"]:
                node["node_id"] = identities[node["node_id"]]
                if node["kind"] == "set" and node["config"]["primary_input"] is not None:
                    node["config"]["primary_input"] = identities[node["config"]["primary_input"]]
                if node["kind"] == "filter":
                    for condition in node["config"]["conditions"]:
                        if condition["kind"] != "formula":
                            condition["sort_node_id"] = identities[condition["sort_node_id"]]
            for edge in graph["edges"]:
                edge.update(edge_id=str(uuid4()), source=identities[edge["source"]], target=identities[edge["target"]])
            now = self.clock.now()
            copied = Workflow(
                workflow_id=uuid4(),
                name=name,
                revision=1,
                graph=WorkflowGraph.model_validate(graph),
                copied_from=origin,
                created_at=now,
                updated_at=now,
            )
            self._replace_unit_references(TradingUnitRepository(unit.connection), copied)
            unit.workflows.insert(copied, request_id)
            unit.commit()
            return copied

    def set_archived(self, workflow_id: UUID, archived: bool, expected_revision: int) -> Workflow:
        """
        归档或恢复保留全部修订；两种操作都暂停并关闭提交授权。
        运行期推进和未发计划失效由后续运行控制票接入同一业务命令。
        """
        with self.store.transaction() as unit:
            workflow = unit.workflows.get(workflow_id)
            if workflow is None:
                raise KeyError(workflow_id)
            if workflow.revision != expected_revision:
                self._conflict(unit.workflows, workflow, expected_revision)
            saved = workflow.model_copy(
                update={
                    "archived": archived,
                    "paused": True,
                    "submission_enabled": False,
                    "revision": workflow.revision + 1,
                    "updated_at": self.clock.now(),
                }
            )
            self._replace_unit_references(TradingUnitRepository(unit.connection), saved)
            unit.workflows.save(saved)
            unit.commit()
            return saved

    def revision(self, workflow_id: UUID, revision: int) -> Workflow | None:
        """
        查询历史修订，不依赖最新配置重建历史。
        """
        with self.store.transaction() as unit:
            return unit.workflows.revision(workflow_id, revision)

    @staticmethod
    def _name(name: str) -> str:
        name = name.strip()
        if not 1 <= len(name) <= 100:
            raise ContractViolation("工作流名称须为 1 至 100 个字符。", fields=("name",))
        return name

    def get(self, workflow_id: UUID) -> Workflow | None:
        """
        读取当前保存状态；不存在返回 None。
        """
        with self.store.transaction() as unit:
            return unit.workflows.get(workflow_id)

    def list(self, offset: int = 0, limit: int = 50) -> WorkflowPage:
        """
        返回分页与总数，列表刷新不启动任何计算或外部查询。
        """
        with self.store.transaction() as unit:
            items, total = unit.workflows.list(offset, limit)
        return WorkflowPage(items=items, total=total, updated_at=self.clock.now())
