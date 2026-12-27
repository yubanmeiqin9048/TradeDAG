"""
账户与归属 HTTP 路由；普通查询仅读取保存结果，不触发外部终端采集，主动核对与归属确认交由外层编排执行。
"""

from __future__ import annotations

from typing import Annotated, Protocol

from fastapi import APIRouter, Depends, Request
from tradedag_sdk.types import Problem, Rejected

from tradedag.trading.account.service import AccountService
from tradedag.trading.models import (
    AccountReconciliation,
    AccountResources,
    AccountSnapshot,
    Allocation,
    AllocationView,
    Unassigned,
)


class AccountOrchestration(Protocol):
    """
    外层编排暴露给账户 HTTP 路由的主动刷新与归属确认入口。
    """

    def refresh_account(self) -> AccountReconciliation: ...
    def confirm_allocation(self, allocation_id: str) -> AllocationView: ...


async def _account(request: Request) -> AccountService:
    return request.app.state.account


async def _coordinator(request: Request) -> AccountOrchestration:
    coordinator = getattr(request.app.state, "coordinator", None) or getattr(request.app.state, "orchestrator", None)
    if coordinator is None:
        raise Rejected(Problem("unsupported", "工作台未装配完整账户核对"))
    return coordinator


type AccountDep = Annotated[AccountService, Depends(_account)]
type AccountOrchestrationDep = Annotated[AccountOrchestration, Depends(_coordinator)]

router = APIRouter(prefix="/api/workbench", tags=["P05"])


@router.get("/account", operation_id="account_snapshot")
def account_snapshot(account: AccountDep) -> AccountSnapshot:
    """
    读取最近保存的终端实测账户快照，不触发外部采集。
    """
    return account.latest_account()


@router.get("/account/reconciliation", operation_id="account_reconciliation")
def account_reconciliation(account: AccountDep) -> AccountReconciliation | None:
    """
    读取最近保存的完整账户核对结果，不触发外部采集。
    """
    return account.latest_reconciliation()


@router.get("/account/resources", operation_id="account_resources")
def account_resources(account: AccountDep) -> AccountResources:
    """
    在单次只读事务内返回基于最近保存基准与当前账本预占的账户推算资源，不触发外部采集。
    """
    with account.uow.read() as tx:
        return account.account_resources(tx)


@router.post("/account/refresh", operation_id="refresh_account")
def refresh_account(coordinator: AccountOrchestrationDep) -> AccountReconciliation:
    """
    通过外层编排主动触发一次完整账户采集与核对。
    """
    return coordinator.refresh_account()


@router.get("/account/unassigned", operation_id="unassigned_assets")
def unassigned_assets(account: AccountDep) -> Unassigned:
    """
    读取保存基准下的未分配资产及当前差异提示，不触发外部采集。
    """
    return account.latest_unassigned()


@router.post("/allocations", operation_id="preview_allocation")
def preview_allocation(account: AccountDep, body: Allocation) -> AllocationView:
    """
    基于本地保存的未分配资产与交易单元占用生成资产归属预览。
    """
    return account.preview_allocation(body)


@router.post("/allocations/{allocation_id}/confirm", operation_id="confirm_allocation")
def confirm_allocation(coordinator: AccountOrchestrationDep, allocation_id: str) -> AllocationView:
    """
    通过外层编排执行完整账户核对，并在短写事务内原子确认资产归属。
    """
    return coordinator.confirm_allocation(allocation_id)
