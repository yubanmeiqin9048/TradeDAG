"""
待处理首屏聚合查询路由；在单次只读事务内返回计划、原单、轮次、目录及完整范围统计的一致快照。
"""

from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from api.forms import PendingCounts, PendingOverview
from contracts.common import BEIJING, Clock
from contracts.ledger import TradingEnvironment
from contracts.workflows import Run
from execution_rules.service import WorkbenchExecution
from portfolio.ledger import WorkbenchLedger
from scheduler.service import WorkflowService

QUEUE_LIMIT = 200
INVALID_LIMIT = 6
FAILED_RUN_LIMIT = 50
_ZERO = Decimal(0)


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
    execution: ExecutionDep,
    workflows: WorkflowsDep,
    ledger: LedgerDep,
    clock: ClockDep,
    environment: TradingEnvironment | None = None,
) -> PendingOverview:
    """
    先在独立写阶段落盘到期未发计划，再于单次只读事务快照内组合执行、工作流与账本业务查询返回首屏聚合与完整范围计数。

    :param execution: 交易执行服务，提供计划与原单只读事务查询接口。
    :param workflows: 工作流服务，提供轮次与目录只读事务查询接口。
    :param ledger: 资产账本服务，提供交易单元只读事务查询接口。
    :param clock: 工作台统一时钟。
    :param environment: 可选交易环境筛选（live 或 simulated）；为空时返回全部环境。
    :return: 单一快照一致的待处理总览视图及完整范围统计。
    """
    now = clock.now()
    today = now.astimezone(BEIJING).date()
    execution.expire_due_plans(now)
    with execution.uow.read() as tx:
        if environment is None:
            all_pending = execution.pending_plans_in_tx(tx)
            all_authorized = execution.authorized_plans_in_tx(tx)
            all_invalid = execution.recent_invalid_plans_in_tx(tx)
            all_unknown = execution.unknown_orders_in_tx(tx)
            all_evidence = execution.evidence_orders_in_tx(tx)
        else:
            all_pending = execution.pending_plans_in_tx(tx, environment=environment)
            all_authorized = execution.authorized_plans_in_tx(tx, environment=environment)
            all_invalid = execution.recent_invalid_plans_in_tx(tx, environment=environment)
            all_unknown = execution.unknown_orders_in_tx(tx, environment=environment)
            all_evidence = execution.evidence_orders_in_tx(tx, environment=environment)

        all_units = ledger.units(tx, ())
        unit_env = {u.unit_id: u.environment for u in all_units}
        scoped_units = all_units if environment is None else tuple(u for u in all_units if u.environment == environment)
        active_scoped_units = tuple(u for u in scoped_units if not u.archived)
        cash_units = (
            active_scoped_units
            if environment == "simulated"
            else tuple(u for u in active_scoped_units if u.environment == "live")
        )
        active_unit_cash = sum((u.cash for u in cash_units), _ZERO)

        if environment is None:
            raw_failed = workflows.runs_in_tx(tx, status="failed", limit=FAILED_RUN_LIMIT)
            raw_timed_out = workflows.runs_in_tx(tx, status="timed_out", limit=FAILED_RUN_LIMIT)
            today_failed = tuple(r for r in raw_failed if r.started_at.astimezone(BEIJING).date() == today)
            today_timed_out = tuple(r for r in raw_timed_out if r.started_at.astimezone(BEIJING).date() == today)
            today_failed_total = workflows.count_runs_on_date_in_tx(tx, trading_date=today, status="failed")
            today_timed_out_total = workflows.count_runs_on_date_in_tx(tx, trading_date=today, status="timed_out")
        else:
            all_failed = tuple(
                r
                for r in workflows.runs_in_tx(tx, status="failed", limit=None)
                if r.started_at.astimezone(BEIJING).date() == today
            )
            all_timed_out = tuple(
                r
                for r in workflows.runs_in_tx(tx, status="timed_out", limit=None)
                if r.started_at.astimezone(BEIJING).date() == today
            )
            combined_runs: list[Run] = list(all_failed) + list(all_timed_out)
            run_envs = workflows.run_environments_in_tx(tx, combined_runs, unit_env)
            today_failed = tuple(r for r in all_failed if environment in run_envs.get(r.run_id, frozenset()))
            today_timed_out = tuple(r for r in all_timed_out if environment in run_envs.get(r.run_id, frozenset()))
            today_failed_total = len(today_failed)
            today_timed_out_total = len(today_timed_out)

        projected_unknown = execution.project_orders_in_tx(tx, all_unknown[:QUEUE_LIMIT])
        projected_evidence = execution.project_orders_in_tx(tx, all_evidence[:QUEUE_LIMIT])
        workflow_list = workflows.workflows_in_tx(tx, limit=QUEUE_LIMIT)
        active_workflows, running_workflows = workflows.workflow_activity_counts_in_tx(tx)

    return PendingOverview(
        pending_plans=all_pending[:QUEUE_LIMIT],
        authorized_plans=all_authorized[:QUEUE_LIMIT],
        invalid_plans=all_invalid[:INVALID_LIMIT],
        unknown_orders=projected_unknown,
        evidence_orders=projected_evidence,
        failed_runs=today_failed[:FAILED_RUN_LIMIT],
        timed_out_runs=today_timed_out[:FAILED_RUN_LIMIT],
        units=scoped_units[:QUEUE_LIMIT],
        workflows=workflow_list,
        counts=PendingCounts(
            pending_plans=len(all_pending),
            authorized_plans=len(all_authorized),
            invalid_plans=len(all_invalid),
            unknown_orders=len(all_unknown),
            evidence_orders=len(all_evidence),
            failed_runs=today_failed_total,
            timed_out_runs=today_timed_out_total,
            units=len(scoped_units),
            active_units=len(active_scoped_units),
            active_unit_cash=active_unit_cash,
            active_cash_units=len(cash_units),
            active_workflows=active_workflows,
            running_workflows=running_workflows,
        ),
        environment=environment,
        refreshed_at=clock.now(),
    )
