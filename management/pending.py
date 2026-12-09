"""
待处理首屏聚合查询路由；在单次只读事务内返回计划、原单、轮次与目录的一致快照。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from contracts.common import Clock
from execution_rules.service import WorkbenchExecution
from management.forms import PendingOverview
from portfolio.ledger import WorkbenchLedger
from scheduler.service import WorkflowService

QUEUE_LIMIT = 200
INVALID_LIMIT = 6
FAILED_RUN_LIMIT = 50
RECENT_RUN_LIMIT = 6


async def _execution(request: Request) -> WorkbenchExecution:
    return request.app.state.execution


async def _workflows(request: Request) -> WorkflowService:
    return request.app.state.workflows


async def _ledger(request: Request) -> WorkbenchLedger:
    return request.app.state.ledger


async def _clock(request: Request) -> Clock:
    return request.app.state.clock


type ExecutionDep = Annotated[WorkbenchExecution, Depends(_execution)]
type WorkflowsDep = Annotated[WorkflowService, Depends(_workflows)]
type LedgerDep = Annotated[WorkbenchLedger, Depends(_ledger)]
type ClockDep = Annotated[Clock, Depends(_clock)]

router = APIRouter(prefix="/api/workbench", tags=["P08"])


@router.get("/pending", operation_id="pending_overview")
def pending_overview(
    execution: ExecutionDep, workflows: WorkflowsDep, ledger: LedgerDep, clock: ClockDep
) -> PendingOverview:
    """
    先在独立写阶段落盘到期未发计划，再于单次只读事务快照内组合执行、工作流与账本业务查询返回首屏聚合。

    :param execution: 交易执行服务，提供计划与原单只读事务查询接口。
    :param workflows: 工作流服务，提供轮次与目录只读事务查询接口。
    :param ledger: 资产账本服务，提供交易单元只读事务查询接口。
    :param clock: 工作台统一时钟。
    :return: 单一快照一致的待处理总览视图。
    """
    now = clock.now()
    execution.expire_due_plans(now)
    with execution.uow.read() as tx:
        pending_plans = execution.pending_plans_in_tx(tx, limit=QUEUE_LIMIT)
        authorized_plans = execution.authorized_plans_in_tx(tx, limit=QUEUE_LIMIT)
        invalid_plans = execution.recent_invalid_plans_in_tx(tx, limit=INVALID_LIMIT)
        unknown_orders = execution.unknown_orders_in_tx(tx, limit=QUEUE_LIMIT)
        evidence_orders = execution.evidence_orders_in_tx(tx, limit=QUEUE_LIMIT)
        failed_runs = workflows.runs_in_tx(tx, status="failed", limit=FAILED_RUN_LIMIT)
        timed_out_runs = workflows.runs_in_tx(tx, status="timed_out", limit=FAILED_RUN_LIMIT)
        recent_runs = workflows.runs_in_tx(tx, limit=RECENT_RUN_LIMIT)
        units = ledger.units(tx, ())[:QUEUE_LIMIT]
        workflow_list = workflows.workflows_in_tx(tx, limit=QUEUE_LIMIT)
    return PendingOverview(
        pending_plans=pending_plans,
        authorized_plans=authorized_plans,
        invalid_plans=invalid_plans,
        unknown_orders=unknown_orders,
        evidence_orders=evidence_orders,
        failed_runs=failed_runs,
        timed_out_runs=timed_out_runs,
        recent_runs=recent_runs,
        units=units,
        workflows=workflow_list,
        refreshed_at=clock.now(),
    )
