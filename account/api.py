"""
账户与归属 HTTP 路由；普通查询仅读取保存结果，不触发外部终端采集。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from contracts.ledger import AccountReconciliation, AccountResources, AccountSnapshot
from management.forms import Allocation, AllocationView, Unassigned

from .service import AccountService


async def _account(request: Request) -> AccountService:
    return request.app.state.account


type AccountDep = Annotated[AccountService, Depends(_account)]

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
def refresh_account(account: AccountDep) -> AccountReconciliation:
    """
    主动触发一次完整账户采集与核对。
    """
    return account.refresh_account()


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
def confirm_allocation(account: AccountDep, allocation_id: str) -> AllocationView:
    """
    执行完整账户核对并在短写事务内原子确认资产归属。
    """
    return account.confirm_allocation(allocation_id)
