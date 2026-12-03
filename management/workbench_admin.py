"""
工作台宿主管理接口。配置视图仅表示已保存，不将其解释成连通或账户证据。
"""

from collections.abc import Callable
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query

from app.terminal_plugins import TerminalPlugins
from contracts.common import Clock, Page, Problem, Rejected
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
from management.workbench_http import Key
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
    reconcile: Callable[[], object],
    active: dict[ConnectionId, tuple[str, str]],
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
    def configure_terminal(body: TerminalConfiguration, key: Key) -> TerminalView:
        return terminal.configure(body, key)

    @api.post("/terminal/connect", operation_id="connect_terminal")
    def connect_terminal(key: Key) -> TerminalView:
        terminal.connect()
        reconcile()
        return terminal.view()

    @api.put("/connections/{connection_id}", operation_id="configure_connection")
    def configure(connection_id: ConnectionId, body: ConnectionSettings, key: Key) -> ConnectionView:
        return settings.update(connection_id, "endpoint", body.endpoint, key, "configure")

    @api.put("/connections/{connection_id}/credential", operation_id="set_credential")
    def credential(connection_id: ConnectionId, body: Credential, key: Key) -> ConnectionView:
        value = body.secret.get_secret_value()
        if not value or connection_id == "eltdx":
            raise Rejected(Problem("invalid", "凭据为空或连接不使用凭据"))
        return settings.update(connection_id, "secret", value, key, "set")

    @api.delete("/connections/{connection_id}/credential", operation_id="clear_credential")
    def clear(connection_id: ConnectionId, key: Key) -> ConnectionView:
        return settings.update(connection_id, "secret", "", key, "clear")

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
    def refresh_status(key: Key) -> tuple[ServiceStatus, ...]:
        return status()

    @api.get("/backups", operation_id="list_backups")
    def list_backups(
        offset: Annotated[int, Query(ge=0)] = 0, limit: Annotated[int, Query(ge=1)] = 50
    ) -> Page[BackupEntry]:
        rows, total = backups.list(offset, limit)
        return Page(rows, total, clock.now())

    @api.post("/backups", operation_id="create_backup")
    def create(key: Key) -> Backup:
        return backups.create(key)

    @api.post("/backups/{backup_id}/verify", operation_id="verify_backup")
    def verify(backup_id: str, key: Key) -> Backup:
        return backups.verify(backup_id)

    @api.post("/backups/{backup_id}/restore", operation_id="restore_backup")
    def restore(backup_id: str, body: RestoreTarget, key: Key) -> Restored:
        return backups.restore(backup_id, body.directory, key)

    return api
