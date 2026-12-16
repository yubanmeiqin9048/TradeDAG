"""
P06 管理路由。路径已包含工作台前缀，业务拒绝由 P08 统一映射为 Problem 正文。
"""

from datetime import datetime
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Depends, Query, Request

from account.service import AccountService
from api.http import Key
from contracts.common import Page
from contracts.execution import (
    Batch,
    BookedFill,
    Order,
    OrderEvidence,
    OrderSummary,
    Plan,
    PlanCancellationConflict,
    PlanningSkip,
    PlanResources,
    SimulatedMatch,
)
from contracts.ledger import TradingEnvironment
from execution_rules.service import WorkbenchExecution

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]


class ExecutionCommands(Protocol):
    """
    外层编排或独立执行服务提供的写操作入口。
    """

    def confirm_plan(self, plan_id: str) -> Order: ...
    def query_order(self, order_id: str, key: str | None = None, *, deadline: datetime | None = None) -> Order: ...
    def cancel_order(self, order_id: str, key: str) -> Order: ...
    def reconcile_order(self, order_id: str, evidence: OrderEvidence, key: str | None = None) -> Order: ...


async def _execution(request: Request) -> WorkbenchExecution:
    return request.app.state.execution


async def _commands(request: Request) -> ExecutionCommands:
    return getattr(request.app.state, "orchestrator", request.app.state.execution)


async def _account(request: Request) -> AccountService:
    return request.app.state.account


type ExecutionDep = Annotated[WorkbenchExecution, Depends(_execution)]
type ExecutionCommandsDep = Annotated[ExecutionCommands, Depends(_commands)]
type AccountDep = Annotated[AccountService, Depends(_account)]

router = APIRouter(prefix="/api/workbench", tags=["P06"])


def _page[T](execution: WorkbenchExecution, items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
    return Page(items[offset : offset + limit], len(items), execution.clock.now())


@router.get("/batches", operation_id="list_batches")
def list_batches(
    execution: ExecutionDep, offset: Offset = 0, limit: Limit = 50, run_id: str | None = None
) -> Page[Batch]:
    with execution.uow.read() as tx:
        return _page(execution, execution.batches_in_tx(tx, run_id=run_id), offset, limit)


@router.get("/batches/{batch_id}", operation_id="get_batch")
def get_batch(execution: ExecutionDep, batch_id: str) -> Batch:
    with execution.uow.read() as tx:
        return execution.get_batch_in_tx(tx, batch_id)


@router.get("/batches/{batch_id}/skips", operation_id="batch_skips")
def batch_skips(execution: ExecutionDep, batch_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[PlanningSkip]:
    """
    查询该批次未生成计划的意图及裁决时的阻挡身份。
    """
    with execution.uow.read() as tx:
        return _page(execution, execution.batch_skips_in_tx(tx, batch_id), offset, limit)


@router.get("/plans", operation_id="list_plans")
def list_plans(
    execution: ExecutionDep,
    offset: Offset = 0,
    limit: Limit = 50,
    batch_id: str | None = None,
    unit_id: str | None = None,
    status: str | None = None,
    expired: bool = False,
    environment: TradingEnvironment | None = None,
) -> Page[Plan]:
    execution.expire_due_plans(execution.clock.now())
    plan_status: Literal["preview", "pending", "authorized", "invalid", "submitted"] | None = None
    if not expired and status is not None:
        if status not in ("preview", "pending", "authorized", "invalid", "submitted"):
            return _page(execution, (), offset, limit)
        plan_status = status
    with execution.uow.read() as tx:
        plans = execution.plans_in_tx(
            tx, batch_id=batch_id, unit_id=unit_id, status=plan_status, expired=expired, environment=environment
        )
        return _page(execution, plans, offset, limit)


@router.get("/plans/{plan_id}", operation_id="get_plan")
def get_plan(execution: ExecutionDep, plan_id: str) -> Plan:
    return execution.get_plan(plan_id)


@router.get("/plans/{plan_id}/resources", operation_id="plan_resources")
def plan_resources(execution: ExecutionDep, account: AccountDep, plan_id: str) -> PlanResources:
    """
    在同一只读事务内查询计划金额、交易单元与账户推算资源，使用最近保存的账户核对基准。
    """
    with execution.uow.read() as tx:
        return account.plan_resources(tx, execution.get_plan_in_tx(tx, plan_id))


@router.post("/plans/{plan_id}/confirm", operation_id="confirm_plan")
def confirm_plan(commands: ExecutionCommandsDep, plan_id: str) -> Order:
    return commands.confirm_plan(plan_id)


@router.post(
    "/plans/{plan_id}/cancel", operation_id="cancel_plan", responses={409: {"model": PlanCancellationConflict}}
)
def cancel_plan(execution: ExecutionDep, plan_id: str) -> Plan:
    return execution.cancel_plan(plan_id)


@router.get("/orders", operation_id="list_orders")
def list_orders(
    execution: ExecutionDep,
    offset: Offset = 0,
    limit: Limit = 50,
    plan_id: str | None = None,
    unit_id: str | None = None,
    reconciliation: str | None = None,
    environment: TradingEnvironment | None = None,
) -> Page[Order]:
    if reconciliation is not None and reconciliation not in ("tracking", "needs_evidence", "reconciled"):
        return _page(execution, (), offset, limit)
    with execution.uow.read() as tx:
        orders = execution.orders_in_tx(
            tx, plan_id=plan_id, unit_id=unit_id, reconciliation=reconciliation, environment=environment
        )
        return _page(execution, orders, offset, limit)


@router.get("/orders/summary", operation_id="order_summary")
def order_summary(execution: ExecutionDep) -> OrderSummary:
    """
    统计各核对状态及发送结果未知的原单计数，供执行与核对页单次读取筛选标签角标。
    """
    with execution.uow.read() as tx:
        return execution.order_summary_in_tx(tx)


@router.get("/orders/{order_id}", operation_id="get_order")
def get_order(execution: ExecutionDep, order_id: str) -> Order:
    return execution.get_order(order_id)


@router.post("/orders/{order_id}/query", operation_id="query_order")
def query_order(commands: ExecutionCommandsDep, order_id: str, key: Key) -> Order:
    return commands.query_order(order_id, key)


@router.post("/orders/{order_id}/cancel", operation_id="cancel_order")
def cancel_order(commands: ExecutionCommandsDep, order_id: str, key: Key) -> Order:
    return commands.cancel_order(order_id, key)


@router.get("/orders/{order_id}/fills", operation_id="order_fills")
def order_fills(execution: ExecutionDep, order_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[BookedFill]:
    with execution.uow.read() as tx:
        return _page(execution, execution.list_order_fills_in_tx(tx, order_id), offset, limit)


@router.get("/orders/{order_id}/matches", operation_id="order_matches")
def order_matches(
    execution: ExecutionDep, order_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[SimulatedMatch]:
    """
    查询模拟委托的逐次撮合依据、各档成交价量、费用差额、剩余数量与等待原因。
    """
    with execution.uow.read() as tx:
        return _page(execution, execution.list_order_matches_in_tx(tx, order_id), offset, limit)


@router.get("/orders/{order_id}/evidence", operation_id="order_evidence")
def order_evidence(
    execution: ExecutionDep, order_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[OrderEvidence]:
    with execution.uow.read() as tx:
        return _page(execution, execution.list_order_evidence_in_tx(tx, order_id), offset, limit)


@router.post("/orders/{order_id}/evidence", operation_id="reconcile_order")
def reconcile_order(commands: ExecutionCommandsDep, order_id: str, key: Key, evidence: OrderEvidence) -> Order:
    return commands.reconcile_order(order_id, evidence, key)
