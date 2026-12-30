"""
交易执行与核对管理路由。路径已包含工作台前缀，业务拒绝由应用层统一映射为 Problem 正文。
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal, Protocol

from fastapi import APIRouter, Depends, Query, Request

from tradedag.http.core import Key
from tradedag.kernel.types import Page, SortOrder
from tradedag.trading.account.service import AccountService
from tradedag.trading.execution.service import WorkbenchExecution
from tradedag.trading.ledger.service import WorkbenchLedger
from tradedag.trading.models import (
    Batch,
    BookedFill,
    FillRecord,
    Order,
    OrderEvidence,
    OrderReconciliation,
    OrderSummary,
    Plan,
    PlanCancellationConflict,
    PlanningSkip,
    PlanResources,
    PlanStatus,
    SimulatedMatch,
    TradingEnvironment,
)

type Offset = Annotated[int, Query(ge=0)]
type FillSortKey = Literal["time", "price", "shares", "amount"]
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
    coordinator = getattr(request.app.state, "coordinator", None) or getattr(request.app.state, "orchestrator", None)
    return coordinator if coordinator is not None else request.app.state.execution


async def _account(request: Request) -> AccountService:
    return request.app.state.account


async def _ledger(request: Request) -> WorkbenchLedger:
    return request.app.state.ledger


type ExecutionDep = Annotated[WorkbenchExecution, Depends(_execution)]
type ExecutionCommandsDep = Annotated[ExecutionCommands, Depends(_commands)]
type AccountDep = Annotated[AccountService, Depends(_account)]
type LedgerDep = Annotated[WorkbenchLedger, Depends(_ledger)]

router = APIRouter(prefix="/api/workbench", tags=["P06"])


def _page[T](execution: WorkbenchExecution, items: tuple[T, ...], offset: int, limit: int) -> Page[T]:
    return Page(items[offset : offset + limit], len(items), execution.clock.now())


@router.get("/batches", operation_id="list_batches")
def list_batches(
    execution: ExecutionDep, offset: Offset = 0, limit: Limit = 50, run_id: str | None = None
) -> Page[Batch]:
    """
    分页查询交易规划批次，可按工作流运行轮次过滤。
    """
    with execution.uow.read() as tx:
        return _page(execution, execution.batches_in_tx(tx, run_id=run_id), offset, limit)


@router.get("/batches/{batch_id}", operation_id="get_batch")
def get_batch(execution: ExecutionDep, batch_id: str) -> Batch:
    """
    查询单个交易规划批次详情。
    """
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
    cycle_id: str | None = None,
    status: PlanStatus | None = None,
    expired: bool = False,
    environment: TradingEnvironment | None = None,
) -> Page[Plan]:
    """
    分页查询固定交易计划，支持按批次、交易单元、模拟周期、状态、过期标志与环境过滤。
    """
    execution.expire_due_plans(execution.clock.now())
    plan_status: PlanStatus | None = None if expired else status
    with execution.uow.read() as tx:
        plans, total = execution.plans_page_in_tx(
            tx,
            batch_id=batch_id,
            unit_id=unit_id,
            cycle_id=cycle_id,
            status=plan_status,
            expired=expired,
            environment=environment,
            offset=offset,
            limit=limit,
        )
        return Page(plans, total, execution.clock.now())


@router.get("/plans/{plan_id}", operation_id="get_plan")
def get_plan(execution: ExecutionDep, plan_id: str) -> Plan:
    """
    查询单个固定交易计划详情。
    """
    return execution.get_plan(plan_id)


@router.get("/plans/{plan_id}/resources", operation_id="plan_resources")
def plan_resources(execution: ExecutionDep, account: AccountDep, plan_id: str) -> PlanResources:
    """
    在同一只读事务内查询计划金额、交易单元与账户推算资源，使用最近保存的账户核对基准。
    """
    with execution.uow.read() as tx:
        return account.plan_resources(tx, execution.get_plan_in_tx(tx, plan_id))


@router.post("/plans/{plan_id}/confirm", operation_id="confirm_plan")
def confirm_plan(execution: ExecutionDep, commands: ExecutionCommandsDep, plan_id: str) -> Order:
    """
    确认并提交固定交易计划，返回投影后的原单状态。
    """
    return execution.project_order(commands.confirm_plan(plan_id))


@router.post(
    "/plans/{plan_id}/cancel", operation_id="cancel_plan", responses={409: {"model": PlanCancellationConflict}}
)
def cancel_plan(execution: ExecutionDep, plan_id: str) -> Plan:
    """
    取消尚未提交的固定交易计划；若已提交原单返回 409 冲突详情。
    """
    return execution.cancel_plan(plan_id)


@router.get("/orders", operation_id="list_orders")
def list_orders(
    execution: ExecutionDep,
    offset: Offset = 0,
    limit: Limit = 50,
    plan_id: str | None = None,
    unit_id: str | None = None,
    cycle_id: str | None = None,
    reconciliation: OrderReconciliation | None = None,
    environment: TradingEnvironment | None = None,
    open_only: bool = False,
    order: SortOrder = "asc",
) -> Page[Order]:
    """
    分页查询委托原单列表，支持按计划、交易单元、模拟周期、核对状态、环境、开放标志过滤与排序。
    """
    with execution.uow.read() as tx:
        orders, total = execution.orders_page_in_tx(
            tx,
            plan_id=plan_id,
            unit_id=unit_id,
            cycle_id=cycle_id,
            reconciliation=reconciliation,
            environment=environment,
            open_only=open_only,
            order=order,
            offset=offset,
            limit=limit,
        )
        return Page(execution.project_orders_in_tx(tx, orders), total, execution.clock.now())


@router.get("/orders/summary", operation_id="order_summary")
def order_summary(
    execution: ExecutionDep,
    environment: TradingEnvironment | None = None,
    unit_id: str | None = None,
    cycle_id: str | None = None,
) -> OrderSummary:
    """
    统计各核对状态及发送结果未知的原单计数，支持按交易环境、交易单元与模拟周期过滤，供执行与核对页单次读取筛选标签角标。
    """
    with execution.uow.read() as tx:
        return execution.order_summary_in_tx(tx, environment=environment, unit_id=unit_id, cycle_id=cycle_id)


@router.get("/orders/{order_id}", operation_id="get_order")
def get_order(execution: ExecutionDep, order_id: str) -> Order:
    """
    查询单笔原单投影状态。
    """
    with execution.uow.read() as tx:
        return execution.project_order_in_tx(tx, execution.get_order_in_tx(tx, order_id))


@router.post("/orders/{order_id}/query", operation_id="query_order")
def query_order(execution: ExecutionDep, commands: ExecutionCommandsDep, order_id: str, key: Key) -> Order:
    """
    主动向终端查询单笔原单最新状态并应用观测证据。
    """
    return execution.project_order(commands.query_order(order_id, key))


@router.post("/orders/{order_id}/cancel", operation_id="cancel_order")
def cancel_order(execution: ExecutionDep, commands: ExecutionCommandsDep, order_id: str, key: Key) -> Order:
    """
    对在途原单发起幂等撤单请求。
    """
    return execution.project_order(commands.cancel_order(order_id, key))


@router.get("/fills", operation_id="list_fills")
def list_fills(
    execution: ExecutionDep,
    ledger: LedgerDep,
    offset: Offset = 0,
    limit: Limit = 50,
    environment: TradingEnvironment | None = None,
    unit_id: str | None = None,
    order_id: str | None = None,
    cycle_id: str | None = None,
    sort: FillSortKey = "time",
    order: SortOrder = "desc",
) -> Page[FillRecord]:
    """
    分页查询工作台已入账成交记录，支持按交易环境、交易单元、原单与模拟周期筛选以及按时间、均价、股数或金额排序。
    """
    with execution.uow.read() as tx:
        records, total = execution.list_fill_records_page_in_tx(
            tx,
            fee_lookup=lambda fill_ids: ledger.fill_fees_in_tx(tx, fill_ids),
            environment=environment,
            unit_id=unit_id,
            order_id=order_id,
            cycle_id=cycle_id,
            sort=sort,
            order=order,
            offset=offset,
            limit=limit,
        )
        return Page(records, total, execution.clock.now())


@router.get("/orders/{order_id}/fills", operation_id="order_fills")
def order_fills(
    execution: ExecutionDep,
    order_id: str,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[BookedFill]:
    """
    分页查询指定原单关联的已入账成交明细。
    """
    with execution.uow.read() as tx:
        items = execution.list_order_fills_in_tx(tx, order_id)
        return _page(execution, items[::-1] if order == "desc" else items, offset, limit)


@router.get("/orders/{order_id}/matches", operation_id="order_matches")
def order_matches(
    execution: ExecutionDep,
    order_id: str,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[SimulatedMatch]:
    """
    查询模拟委托的逐次撮合依据、各档成交价量、费用差额、剩余数量与等待原因。
    """
    with execution.uow.read() as tx:
        items = execution.list_order_matches_in_tx(tx, order_id)
        return _page(execution, items[::-1] if order == "desc" else items, offset, limit)


@router.get("/orders/{order_id}/evidence", operation_id="order_evidence")
def order_evidence(
    execution: ExecutionDep,
    order_id: str,
    order: SortOrder = "asc",
    offset: Offset = 0,
    limit: Limit = 50,
) -> Page[OrderEvidence]:
    """
    分页查询指定原单的历史核对证据。
    """
    with execution.uow.read() as tx:
        items = execution.list_order_evidence_in_tx(tx, order_id)
        return _page(execution, items[::-1] if order == "desc" else items, offset, limit)


@router.post("/orders/{order_id}/evidence", operation_id="reconcile_order")
def reconcile_order(
    execution: ExecutionDep, commands: ExecutionCommandsDep, order_id: str, key: Key, evidence: OrderEvidence
) -> Order:
    """
    向指定原单提交人工核对或补充证据并重新投影状态。
    """
    return execution.project_order(commands.reconcile_order(order_id, evidence, key))
