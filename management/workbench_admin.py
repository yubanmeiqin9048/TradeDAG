"""
工作台宿主管理接口。配置视图仅表示已保存，不将其解释成连通或账户证据。
"""

from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Query

from app.terminal_plugins import TerminalPlugins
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


def router(
    settings: Settings,
    backups: Backups,
    calendar: XshgCalendar,
    clock: Clock,
    observation: Callable[[ConnectionId], tuple[datetime, bool] | None],
    worker_status: Callable[[], tuple[ServiceStatus, ...]],
    terminal: TerminalPlugins,
    reconcile: Callable[[], AccountReconciliation],
    active: dict[ConnectionId, tuple[str, str]],
    on_status_change: Callable[[], None] = lambda: None,
) -> APIRouter:
    """
    挂载本机维护动作；恢复只发布独立副本，不改变运行实例。
    """
    api = APIRouter(prefix="/api/workbench", tags=["P08"])

    @api.get("/connections", operation_id="connections")
    def connections() -> tuple[ConnectionView, ...]:
        return tuple(settings.view(kind) for kind in active)

    @api.get("/terminal", operation_id="get_terminal")
    def get_terminal() -> TerminalView:
        return terminal.view()

    @api.put("/terminal", operation_id="configure_terminal")
    def configure_terminal(body: TerminalConfiguration) -> TerminalView:
        result = terminal.configure(body)
        on_status_change()
        return result

    @api.post("/terminal/connect", operation_id="connect_terminal")
    def connect_terminal() -> TerminalView:
        terminal.require_active_configuration()
        result = reconcile()
        on_status_change()
        if result.checks.identity.state != "verified":
            code = "blocked" if result.checks.identity.state == "failed" else "read_failed"
            reason = result.checks.identity.reason if code == "blocked" else result.checks.activity.reason
            raise Rejected(Problem(code, reason or "未能核验终端账户"))
        return terminal.view()

    @api.put("/connections/{connection_id}", operation_id="configure_connection")
    def configure(connection_id: ConnectionId, body: ConnectionSettings) -> ConnectionView:
        result = settings.update(connection_id, "endpoint", body.endpoint)
        on_status_change()
        return result

    @api.put("/connections/{connection_id}/credential", operation_id="set_credential")
    def credential(connection_id: Literal["gushi"], body: Credential) -> ConnectionView:
        value = body.secret.get_secret_value()
        if not value:
            raise Rejected(Problem("invalid", "凭据不能为空"))
        result = settings.update(connection_id, "secret", value)
        on_status_change()
        return result

    @api.delete("/connections/{connection_id}/credential", operation_id="clear_credential")
    def clear(connection_id: Literal["gushi"]) -> ConnectionView:
        result = settings.update(connection_id, "secret", "")
        on_status_change()
        return result

    @api.get("/status", operation_id="get_status")
    def status() -> tuple[ServiceStatus, ...]:
        rows = []
        for kind, (endpoint, secret) in active.items():
            limited = kind != "eltdx" and not (endpoint and secret)
            reason = (
                "连接设置已保存，重启后生效"
                if (endpoint, secret) != settings.parameters(kind)
                else "必要设置未配置"
                if limited
                else "尚无可验证的连通证据"
            )
            evidence = observation(kind)
            if evidence and not limited and (endpoint, secret) == settings.parameters(kind):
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
                    ServiceStatus(
                        service=kind, state="limited" if limited else "unknown", checked_at=None, reason=reason
                    )
                )
        now = clock.now()
        rows.append(
            ServiceStatus(
                service="calendar",
                state=calendar.trading_day(now.astimezone(BEIJING).date()),
                checked_at=now,
                reason=None,
            )
        )
        return (*rows, terminal.status(), *worker_status())

    @api.post("/status/refresh", operation_id="refresh_status")
    def refresh_status() -> tuple[ServiceStatus, ...]:
        result = status()
        on_status_change()
        return result

    @api.get("/backups", operation_id="list_backups")
    def list_backups(
        offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1)] = 50
    ) -> Page[BackupEntry]:
        rows, total = backups.list(offset, limit)
        return Page(rows, total, clock.now())

    @api.post("/backups", operation_id="create_backup")
    def create() -> Backup:
        return backups.create()

    @api.post("/backups/{backup_id}/verify", operation_id="verify_backup")
    def verify(backup_id: str) -> Backup:
        return backups.verify(backup_id)

    @api.post("/backups/{backup_id}/restore", operation_id="restore_backup")
    def restore(backup_id: str, body: RestoreTarget) -> Restored:
        return backups.restore(backup_id, body.directory)

    return api
