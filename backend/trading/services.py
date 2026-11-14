from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Lock
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from trading.models import BusinessSettings, TaskRecord

Action = Literal[
    "status_check", "pull_candidates", "screen_candidates", "buy_check", "sell_check"
]
Trigger = Literal["manual", "scheduler"]
TaskStatus = Literal[
    "queued", "running", "completed", "blocked", "failed", "interrupted"
]


class OperationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    action: Action
    target_id: str | None = Field(default=None, max_length=128)


class TaskProgress(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    operation_id: str
    request_id: str
    action: str
    target_id: str | None
    trigger: str
    configuration_version: int
    status: TaskStatus
    error_code: str | None
    message: str
    created_at: str
    updated_at: str


class RequestConflict(Exception):
    pass


class TaskService:
    def __init__(
        self,
        engine: Engine,
        terminal_available: bool = False,
        *,
        status_check: Callable[[], None] | None = None,
    ) -> None:
        self.status_check = status_check
        self.engine = engine
        self.terminal_available = terminal_available
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="trading-task"
        )
        self._lock = Lock()
        with Session(engine) as session:
            session.execute(
                update(TaskRecord)
                .where(TaskRecord.status.in_(["queued", "running"]))
                .values(
                    status="interrupted",
                    error_code="restart_requires_review",
                    message="任务因核心重启中断，请先核对记录；系统不会自动重发。",
                    updated_at=datetime.now(UTC).isoformat(),
                )
            )
            session.commit()
        if status_check is not None:
            self._executor.submit(status_check)

    def submit(self, request: OperationRequest, trigger: Trigger) -> TaskProgress:
        with self._lock, Session(self.engine) as session:
            existing = session.scalar(
                select(TaskRecord).where(TaskRecord.request_id == request.request_id)
            )
            if existing is not None:
                if (existing.action, existing.target_id) != (
                    request.action,
                    request.target_id,
                ):
                    raise RequestConflict(
                        "该请求标识已用于其他操作，请查询原任务或使用新标识。"
                    )
                return TaskProgress.model_validate(existing)
            config = session.get_one(BusinessSettings, 1)
            now = datetime.now(UTC).isoformat()
            task = TaskRecord(
                operation_id=str(uuid4()),
                request_id=request.request_id,
                action=request.action,
                target_id=request.target_id,
                trigger=trigger,
                configuration_version=config.version,
                status="queued",
                error_code=None,
                message="操作已接收，等待执行；接收不表示已受理或成交。",
                created_at=now,
                updated_at=now,
            )
            session.add(task)
            session.commit()
            progress = TaskProgress.model_validate(task)
            self._executor.submit(self._execute, task.operation_id)
            return progress

    def _execute(self, operation_id: str) -> None:
        with Session(self.engine) as session:
            task = session.get_one(TaskRecord, operation_id)
            task.status = "running"
            task.updated_at = datetime.now(UTC).isoformat()
            session.commit()
            if task.action == "status_check":
                if self.status_check is not None:
                    self.status_check()
                task.status = "completed"
                task.message = "系统状态检查完成；交易能力仍需单独验收。"
            elif task.action in {"buy_check", "sell_check"}:
                task.status = "blocked"
                task.error_code = (
                    "terminal_unverified"
                    if self.terminal_available
                    else "terminal_unavailable"
                )
                task.message = "交易终端尚未通过 Windows 实机验收，操作已阻止。"
            else:
                task.status = "blocked"
                task.error_code = "capability_unavailable"
                task.message = "来源与筛选能力尚未配置及验收，操作已阻止。"
            task.updated_at = datetime.now(UTC).isoformat()
            session.commit()

    def get(self, operation_id: str) -> TaskProgress | None:
        with Session(self.engine) as session:
            task = session.get(TaskRecord, operation_id)
            return TaskProgress.model_validate(task) if task else None

    def recent(self) -> list[TaskProgress]:
        with Session(self.engine) as session:
            rows = session.scalars(
                select(TaskRecord).order_by(TaskRecord.created_at.desc()).limit(20)
            )
            return [TaskProgress.model_validate(row) for row in rows]

    def wait(self) -> None:
        self._executor.submit(lambda: None).result()

    def close(self) -> None:
        self._executor.shutdown(wait=True)
