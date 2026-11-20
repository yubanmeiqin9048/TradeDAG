"""
交易工作流命令与查询；不驱动旧 Core，也不在数据库事务中访问外部资源。
"""

from uuid import UUID, uuid4

from contracts.common import Clock
from contracts.errors import ContractViolation, RequestConflict
from contracts.workbench import RevisionConflict, Workflow, WorkflowPage
from storage.workbench import WorkbenchStore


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
                if existing.name != name:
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
                raise RevisionConflict(expected_revision, workflow.revision)
            workflow = workflow.model_copy(
                update={"name": name, "revision": workflow.revision + 1, "updated_at": self.clock.now()}
            )
            unit.workflows.save(workflow)
            unit.commit()
            return workflow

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
