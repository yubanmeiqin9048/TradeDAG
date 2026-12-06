"""
工作台宿主管理接口。配置视图仅表示已保存，不将其解释成连通或账户证据。
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.terminal_bridge import TerminalBridge
from contracts.common import Clock, Page, Problem, Rejected
from contracts.ledger import AccountReconciliation
from management.workbench_forms import (
    Backup,
    BackupEntry,
    ConnectionSettings,
    ConnectionView,
    Credential,
    Restored,
    RestoreTarget,
    ServiceStatus,
    TerminalConfiguration,
    TerminalView,
)
from market.calendar import XshgCalendar
from market.sources import BEIJING
from storage.workbench_backups import Backups
from storage.workbench_settings import ConnectionId, Settings


@dataclass(frozen=True)
class AdminState:
    """
    宿主管理路由所需的运行态依赖，挂载于 `app.state.admin`。
    """

    settings: Settings
    backups: Backups
    calendar: XshgCalendar
    clock: Clock
    observation: Callable[[ConnectionId], tuple[datetime, bool] | None]
    worker_status: Callable[[], tuple[ServiceStatus, ...]]
    terminal: TerminalBridge
    reconcile: Callable[[], AccountReconciliation]
    active_connections: dict[ConnectionId, tuple[str, str]]
    market_status: Callable[[], ServiceStatus] | None = None
    on_status_change: Callable[[], None] = lambda: None


async def _admin(request: Request) -> AdminState:
    return request.app.state.admin


type AdminDep = Annotated[AdminState, Depends(_admin)]

router = APIRouter(prefix="/api/workbench", tags=["P08"])


def _collect_status(admin: AdminState) -> tuple[ServiceStatus, ...]:
    rows = []
    for kind, (endpoint, secret) in admin.active_connections.items():
        if kind == "eltdx" and admin.market_status is not None:
            rows.append(admin.market_status())
            continue
        limited = kind != "eltdx" and not (endpoint and secret)
        reason = (
            "连接设置已保存，重启后生效"
            if (endpoint, secret) != admin.settings.parameters(kind)
            else "必要设置未配置"
            if limited
            else "尚无可验证的连通证据"
        )
        evidence = admin.observation(kind)
        if evidence and not limited and (endpoint, secret) == admin.settings.parameters(kind):
            checked, ok = evidence
            rows.append(
                ServiceStatus(
                    service=kind,
                    state="available" if ok else "failed",
                    checked_at=checked,
                    reason=None if ok else "最近读取失败",
                )
            )
        else:
            rows.append(
                ServiceStatus(service=kind, state="limited" if limited else "unknown", checked_at=None, reason=reason)
            )
    now = admin.clock.now()
    rows.append(
        ServiceStatus(
            service="calendar",
            state=admin.calendar.trading_day(now.astimezone(BEIJING).date()),
            checked_at=now,
            reason=None,
        )
    )
    return (*rows, admin.terminal.status(), *admin.worker_status())


@router.get("/connections", operation_id="connections")
def connections(admin: AdminDep) -> tuple[ConnectionView, ...]:
    return tuple(admin.settings.view(kind) for kind in admin.active_connections)


@router.get("/terminal", operation_id="get_terminal")
def get_terminal(admin: AdminDep) -> TerminalView:
    return admin.terminal.view()


@router.put("/terminal", operation_id="configure_terminal")
def configure_terminal(admin: AdminDep, body: TerminalConfiguration) -> TerminalView:
    result = admin.terminal.configure(body)
    admin.on_status_change()
    return result


@router.post("/terminal/connect", operation_id="connect_terminal")
def connect_terminal(admin: AdminDep) -> TerminalView:
    admin.terminal.require_active_configuration()
    result = admin.reconcile()
    admin.on_status_change()
    if result.checks.identity.state != "verified":
        code = "blocked" if result.checks.identity.state == "failed" else "read_failed"
        reason = result.checks.identity.reason if code == "blocked" else result.checks.activity.reason
        raise Rejected(Problem(code, reason or "未能核验终端账户"))
    return admin.terminal.view()


@router.put("/connections/{connection_id}", operation_id="configure_connection")
def configure(admin: AdminDep, connection_id: ConnectionId, body: ConnectionSettings) -> ConnectionView:
    result = admin.settings.update(connection_id, "endpoint", body.endpoint)
    admin.on_status_change()
    return result


@router.put("/connections/{connection_id}/credential", operation_id="set_credential")
def credential(admin: AdminDep, connection_id: Literal["gushi"], body: Credential) -> ConnectionView:
    value = body.secret.get_secret_value()
    if not value:
        raise Rejected(Problem("invalid", "凭据不能为空"))
    result = admin.settings.update(connection_id, "secret", value)
    admin.on_status_change()
    return result


@router.delete("/connections/{connection_id}/credential", operation_id="clear_credential")
def clear(admin: AdminDep, connection_id: Literal["gushi"]) -> ConnectionView:
    result = admin.settings.update(connection_id, "secret", "")
    admin.on_status_change()
    return result


@router.get("/status", operation_id="get_status")
def status(admin: AdminDep) -> tuple[ServiceStatus, ...]:
    return _collect_status(admin)


@router.post("/status/refresh", operation_id="refresh_status")
def refresh_status(admin: AdminDep) -> tuple[ServiceStatus, ...]:
    result = _collect_status(admin)
    admin.on_status_change()
    return result


@router.get("/backups", operation_id="list_backups")
def list_backups(
    admin: AdminDep, offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1)] = 50
) -> Page[BackupEntry]:
    rows, total = admin.backups.list(offset, limit)
    return Page(rows, total, admin.clock.now())


@router.post("/backups", operation_id="create_backup")
def create(admin: AdminDep) -> Backup:
    return admin.backups.create()


@router.post("/backups/{backup_id}/verify", operation_id="verify_backup")
def verify(admin: AdminDep, backup_id: str) -> Backup:
    return admin.backups.verify(backup_id)


@router.post("/backups/{backup_id}/restore", operation_id="restore_backup")
def restore(admin: AdminDep, backup_id: str, body: RestoreTarget) -> Restored:
    return admin.backups.restore(backup_id, body.directory)
