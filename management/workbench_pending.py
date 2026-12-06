"""
待处理首屏聚合查询路由；在单次只读事务内返回计划、原单、轮次与目录的一致快照。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from contracts.common import Clock
from execution_rules.service import WorkbenchExecution
from execution_rules.store import ORDERS, PLANS
from management.workbench_forms import PendingOverview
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
    now = clock.now()
    execution.expire_due_plans(now)
    with execution.uow.read() as tx:
        pending_plans = tuple(sorted(PLANS.select(tx, status="pending"), key=lambda plan: plan.deadline))[:QUEUE_LIMIT]
        authorized_plans = tuple(sorted(PLANS.select(tx, status="authorized"), key=lambda plan: plan.deadline))[
            :QUEUE_LIMIT
        ]
        newest_invalid = reversed(PLANS.select(tx, status="invalid"))
        invalid_plans = tuple(sorted(newest_invalid, key=lambda plan: plan.deadline, reverse=True))[:INVALID_LIMIT]
        unknown_orders = tuple(
            order for order in ORDERS.select(tx, reconciliation="tracking") if order.send_state == "possibly_sent"
        )[:QUEUE_LIMIT]
        evidence_orders = ORDERS.select(tx, reconciliation="needs_evidence")[:QUEUE_LIMIT]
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
