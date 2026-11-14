import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from trading.buying import BuyingService
from trading.market_data import SHANGHAI, Clock, utc_now
from trading.models import BusinessSettings, TaskRecord, TradeOrder
from trading.orders import OrderService
from trading.pools import PoolService
from trading.selling import SellingService

Action = Literal[
    "status_check",
    "pull_candidates",
    "screen_candidates",
    "buy_check",
    "sell_check",
    "sell_resume",
    "order_query",
    "order_cancel",
    "order_retry",
]
Trigger = Literal["manual", "scheduler"]
TaskStatus = Literal[
    "queued", "running", "completed", "blocked", "failed", "interrupted", "waiting"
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
    configuration_snapshot: dict[str, object] | None = None
    requested_date: str | None = None
    batch_id: str | None = None
    status: TaskStatus
    error_code: str | None
    message: str
    created_at: str
    updated_at: str

    @field_validator("configuration_snapshot", mode="before")
    @classmethod
    def parse_snapshot(cls, value: object) -> object:
        return json.loads(value) if isinstance(value, str) else value


class RequestConflict(Exception):
    pass


class TaskService:
    def __init__(
        self,
        engine: Engine,
        terminal_available: bool = False,
        *,
        status_check: Callable[[], None] | None = None,
        pools: PoolService | None = None,
        buying: BuyingService | None = None,
        orders: OrderService | None = None,
        selling: SellingService | None = None,
        clock: Clock = utc_now,
    ) -> None:
        self.status_check = status_check
        self.pools = pools
        self.buying = buying
        self.orders = orders
        self.selling = selling
        self.clock = clock
        self.engine = engine
        self.terminal_available = terminal_available
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="trading-task"
        )
        self._lock = Lock()
        self._queue: list[tuple[int, str]] = []
        with Session(engine) as session:
            session.execute(
                update(TaskRecord)
                .where(TaskRecord.status.in_(["queued", "running"]))
                .values(
                    status="interrupted",
                    error_code="restart_requires_review",
                    message="任务因核心重启中断，请先核对记录；系统不会自动重发。",
                    updated_at=self.clock().isoformat(),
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
            now = self.clock().isoformat()
            capture_target = request.target_id
            if request.action == "sell_resume":
                original = session.get(TradeOrder, request.target_id)
                capture_target = original.pool_id if original else None
            version, snapshot = (
                self.pools.capture(session, capture_target)
                if self.pools is not None
                and request.action
                in {
                    "pull_candidates",
                    "screen_candidates",
                    "buy_check",
                    "sell_check",
                    "sell_resume",
                }
                else (config.version, None)
            )
            task = TaskRecord(
                operation_id=str(uuid4()),
                request_id=request.request_id,
                action=request.action,
                target_id=request.target_id,
                trigger=trigger,
                configuration_version=version,
                configuration_snapshot=snapshot,
                requested_date=self.clock().astimezone(SHANGHAI).date().isoformat(),
                batch_id=None,
                status="queued",
                error_code=None,
                message="操作已接收，等待执行；接收不表示已受理或成交。",
                created_at=now,
                updated_at=now,
            )
            session.add(task)
            session.commit()
            progress = TaskProgress.model_validate(task)
            order = int(json.loads(snapshot)["processing_order"]) if snapshot else 0
            self._queue.append((order, task.operation_id))
            self._executor.submit(self._next)
            return progress

    def _next(self) -> None:
        with self._lock:
            if not self._queue:
                return
            index = min(range(len(self._queue)), key=lambda i: self._queue[i][0])
            _, operation_id = self._queue.pop(index)
        self._execute(operation_id)

    def _execute(self, operation_id: str) -> None:
        with Session(self.engine) as session:
            task = session.get_one(TaskRecord, operation_id)
            task.status = "running"
            task.updated_at = self.clock().isoformat()
            session.commit()
            if task.action == "status_check":
                if self.status_check is not None:
                    self.status_check()
                task.status = "completed"
                task.message = "系统状态检查完成；交易能力仍需单独验收。"
            elif task.action == "pull_candidates" and self.pools is not None:
                self.pools.execute(task)
            elif task.action == "screen_candidates" and self.pools is not None:
                self.pools.execute_screen(task)
            elif task.action == "buy_check" and self.buying is not None:
                self.buying.execute(task)
                if task.status == "completed" and self.orders is not None:
                    self.orders.submit_plan(task)
            elif (
                task.action in {"sell_check", "sell_resume"}
                and self.selling is not None
            ):
                self.selling.execute(task)
            elif (
                task.action in {"order_query", "order_cancel", "order_retry"}
                and self.orders is not None
            ):
                self.orders.execute(task)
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
            task.updated_at = self.clock().isoformat()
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
