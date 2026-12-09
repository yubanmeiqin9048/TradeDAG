"""
P06 管理路由。路径已包含工作台前缀，业务拒绝由 P08 统一映射为 Problem 正文。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from account.service import AccountService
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
)
from management.http import Key
from storage._legacy_bridge import legacy_read_conn

from .planning import EXPIRED_REASON, PLANNED_REASON
from .service import WorkbenchExecution
from .store import BATCHES, EVIDENCE, FILLS, ORDERS, PLANS

type Offset = Annotated[int, Query(ge=0)]
type Limit = Annotated[int, Query(ge=1)]


async def _execution(request: Request) -> WorkbenchExecution:
    return request.app.state.execution


async def _account(request: Request) -> AccountService:
    return request.app.state.account


type ExecutionDep = Annotated[WorkbenchExecution, Depends(_execution)]
type AccountDep = Annotated[AccountService, Depends(_account)]

router = APIRouter(prefix="/api/workbench", tags=["P06"])


def _page[T](execution: WorkbenchExecution, items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
    return Page(items[offset : offset + limit], len(items), execution.clock.now())


@router.get("/batches", operation_id="list_batches")
def list_batches(
    execution: ExecutionDep, offset: Offset = 0, limit: Limit = 50, run_id: str | None = None
) -> Page[Batch]:
    with execution.uow.read() as tx:
        return _page(execution, BATCHES.select(tx, **({"run_id": run_id} if run_id is not None else {})), offset, limit)


@router.get("/batches/{batch_id}", operation_id="get_batch")
def get_batch(execution: ExecutionDep, batch_id: str) -> Batch:
    with execution.uow.read() as tx:
        return BATCHES.get(tx, batch_id)


@router.get("/batches/{batch_id}/skips", operation_id="batch_skips")
def batch_skips(execution: ExecutionDep, batch_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[PlanningSkip]:
    """
    查询该批次未生成计划的意图及裁决时的阻挡身份。
    """
    with execution.uow.read() as tx:
        BATCHES.get(tx, batch_id)
        rows = legacy_read_conn(tx).execute(
            "SELECT intent_id,reason,json_extract(basis,'$.blocking_plan_id'),"
            "json_extract(basis,'$.blocking_order_id') FROM ex_decision "
            "WHERE batch_id=? AND reason<>? ORDER BY rowid",
            (batch_id, PLANNED_REASON),
        )
        return _page(execution, tuple(PlanningSkip(*row) for row in rows), offset, limit)


@router.get("/plans", operation_id="list_plans")
def list_plans(
    execution: ExecutionDep,
    offset: Offset = 0,
    limit: Limit = 50,
    batch_id: str | None = None,
    unit_id: str | None = None,
    status: str | None = None,
    expired: bool = False,
) -> Page[Plan]:
    criteria = {
        k: v for k, v in (("batch_id", batch_id), ("position.unit_id", unit_id), ("status", status)) if v is not None
    }
    execution.expire_due_plans(execution.clock.now())
    with execution.uow.read() as tx:
        if expired:
            criteria.pop("status", None)
            criteria.update(status="invalid", reason=EXPIRED_REASON)
        plans = PLANS.select(tx, **criteria)
        if criteria.get("status") == "invalid":
            newest_first = reversed(plans)
            plans = tuple(sorted(newest_first, key=lambda p: p.deadline, reverse=True))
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
        return account.plan_resources(tx, PLANS.get(tx, plan_id))


@router.post("/plans/{plan_id}/confirm", operation_id="confirm_plan")
def confirm_plan(execution: ExecutionDep, plan_id: str) -> Order:
    return execution.confirm_plan(plan_id)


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
) -> Page[Order]:
    criteria = {k: v for k, v in (("plan_id", plan_id), ("reconciliation", reconciliation)) if v is not None}
    with execution.uow.read() as tx:
        orders = ORDERS.select(tx, **criteria)
        if unit_id is not None:
            plan_ids = {p.plan_id for p in PLANS.select(tx, **{"position.unit_id": unit_id})}
            orders = tuple(o for o in orders if o.plan_id in plan_ids)
        return _page(execution, orders, offset, limit)


@router.get("/orders/summary", operation_id="order_summary")
def order_summary(execution: ExecutionDep) -> OrderSummary:
    """
    统计各核对状态及发送结果未知的原单计数，供执行与核对页单次读取筛选标签角标。
    """
    with execution.uow.read() as tx:
        row = (
            legacy_read_conn(tx)
            .execute(
                "SELECT "
                "COUNT(*),"
                "COALESCE(SUM(CASE WHEN json_extract(body,'$.reconciliation')='tracking' THEN 1 ELSE 0 END), 0),"
                "COALESCE(SUM(CASE WHEN json_extract(body,'$.reconciliation')='needs_evidence' THEN 1 ELSE 0 END), 0),"
                "COALESCE(SUM(CASE WHEN json_extract(body,'$.reconciliation')='reconciled' THEN 1 ELSE 0 END), 0),"
                "COALESCE(SUM(CASE WHEN json_extract(body,'$.reconciliation')='tracking' "
                "AND json_extract(body,'$.send_state')='possibly_sent' THEN 1 ELSE 0 END), 0) "
                "FROM ex_order"
            )
            .fetchone()
        )
        total, tracking, needs_evidence, reconciled, possibly_sent = row if row is not None else (0, 0, 0, 0, 0)
        return OrderSummary(
            total=int(total),
            tracking=int(tracking),
            needs_evidence=int(needs_evidence),
            reconciled=int(reconciled),
            possibly_sent=int(possibly_sent),
            refreshed_at=execution.clock.now(),
        )


@router.get("/orders/{order_id}", operation_id="get_order")
def get_order(execution: ExecutionDep, order_id: str) -> Order:
    return execution.get_order(order_id)


@router.post("/orders/{order_id}/query", operation_id="query_order")
def query_order(execution: ExecutionDep, order_id: str, key: Key) -> Order:
    return execution.query_order(order_id, key)


@router.post("/orders/{order_id}/cancel", operation_id="cancel_order")
def cancel_order(execution: ExecutionDep, order_id: str, key: Key) -> Order:
    return execution.cancel_order(order_id, key)


@router.get("/orders/{order_id}/fills", operation_id="order_fills")
def order_fills(execution: ExecutionDep, order_id: str, offset: Offset = 0, limit: Limit = 50) -> Page[BookedFill]:
    with execution.uow.read() as tx:
        ORDERS.get(tx, order_id)
        return _page(execution, FILLS.select(tx, order_id=order_id), offset, limit)


@router.get("/orders/{order_id}/evidence", operation_id="order_evidence")
def order_evidence(
    execution: ExecutionDep, order_id: str, offset: Offset = 0, limit: Limit = 50
) -> Page[OrderEvidence]:
    with execution.uow.read() as tx:
        ORDERS.get(tx, order_id)
        return _page(execution, EVIDENCE.select(tx, order_id=order_id), offset, limit)


@router.post("/orders/{order_id}/evidence", operation_id="reconcile_order")
def reconcile_order(execution: ExecutionDep, order_id: str, key: Key, evidence: OrderEvidence) -> Order:
    return execution.reconcile_order(order_id, evidence, key)
