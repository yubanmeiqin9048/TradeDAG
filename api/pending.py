"""
待处理首屏聚合查询路由；在单次只读事务内返回计划、原单、轮次、目录及完整范围统计的一致快照。
"""

from datetime import timedelta, timezone
from decimal import Decimal
from typing import Annotated

from fastapi import APIRouter, Depends, Request

from api.forms import PendingCounts, PendingOverview
from contracts.common import Clock
from contracts.ledger import TradingEnvironment
from contracts.workflows import Run
from execution_rules.service import WorkbenchExecution
from portfolio.ledger import WorkbenchLedger
from scheduler.service import WorkflowService

QUEUE_LIMIT = 200
INVALID_LIMIT = 6
FAILED_RUN_LIMIT = 50
RECENT_RUN_LIMIT = 6
_BEIJING = timezone(timedelta(hours=8))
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
    today = now.astimezone(_BEIJING).date()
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

        visible_plans = all_pending[:QUEUE_LIMIT] + all_authorized[:QUEUE_LIMIT] + all_invalid[:INVALID_LIMIT]
        batch_runs = execution.batch_run_ids_in_tx(tx, visible_plans)
        plan_names = workflows.plan_names_in_tx(tx, visible_plans, batch_runs)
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

        all_failed = workflows.runs_in_tx(tx, status="failed", limit=None)
        all_timed_out = workflows.runs_in_tx(tx, status="timed_out", limit=None)
        if environment is None:
            scoped_failed = all_failed
            scoped_timed_out = all_timed_out
            recent_runs = workflows.runs_in_tx(tx, limit=RECENT_RUN_LIMIT)
        else:
            all_recent = workflows.runs_in_tx(tx, limit=None)
            combined_runs: list[Run] = list(all_failed) + list(all_timed_out) + list(all_recent)
            run_envs = workflows.run_environments_in_tx(tx, combined_runs, unit_env)
            scoped_failed = tuple(r for r in all_failed if environment in run_envs.get(r.run_id, frozenset()))
            scoped_timed_out = tuple(r for r in all_timed_out if environment in run_envs.get(r.run_id, frozenset()))
            recent_runs = tuple(r for r in all_recent if environment in run_envs.get(r.run_id, frozenset()))[
                :RECENT_RUN_LIMIT
            ]

        today_failed_total = sum(1 for r in scoped_failed if r.started_at.astimezone(_BEIJING).date() == today)
        today_timed_out_total = sum(1 for r in scoped_timed_out if r.started_at.astimezone(_BEIJING).date() == today)

        workflow_list = workflows.workflows_in_tx(tx, limit=QUEUE_LIMIT)
        active_workflows, running_workflows = workflows.workflow_activity_counts_in_tx(tx)

    return PendingOverview(
        plan_security_names=plan_names,
        pending_plans=all_pending[:QUEUE_LIMIT],
        authorized_plans=all_authorized[:QUEUE_LIMIT],
        invalid_plans=all_invalid[:INVALID_LIMIT],
        unknown_orders=all_unknown[:QUEUE_LIMIT],
        evidence_orders=all_evidence[:QUEUE_LIMIT],
        failed_runs=scoped_failed[:FAILED_RUN_LIMIT],
        timed_out_runs=scoped_timed_out[:FAILED_RUN_LIMIT],
        recent_runs=recent_runs,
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
