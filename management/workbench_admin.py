"""
工作台宿主管理接口。配置视图仅表示已保存，不将其解释成连通或账户证据。
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.plugin_admin import PluginAdmin
from app.terminal_bridge import TerminalBridge
from contracts.common import Clock, Page, Problem, Rejected
from contracts.ledger import AccountReconciliation
from management.workbench_forms import (
    Backup,
    BackupEntry,
    CapabilitySummaryView,
    ConnectionSettings,
    ConnectionView,
    Credential,
    MultipleCapabilitySelection,
    PluginConfigUpdate,
    PluginConfigView,
    PluginsOverview,
    Restored,
    RestoreTarget,
    ServiceStatus,
    SingleCapabilitySelection,
    TerminalConfiguration,
    TerminalView,
)
from market.calendar import XshgCalendar
from market.source_service import BEIJING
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
    plugins: PluginAdmin
    reconcile: Callable[[], AccountReconciliation]
    active_connections: dict[ConnectionId, tuple[str, str]]
    market_status: Callable[[], ServiceStatus] | None = None
    on_status_change: Callable[[], None] = lambda: None


async def _admin(request: Request) -> AdminState:
    return request.app.state.admin


type AdminDep = Annotated[AdminState, Depends(_admin)]

router = APIRouter(prefix="/api/workbench", tags=["P08"])


def _legacy_connection_status(
    admin: AdminState,
    service: Literal["sources", "market"],
    kind: ConnectionId,
) -> ServiceStatus:
    endpoint, secret = admin.active_connections.get(kind, ("", ""))
    limited = kind != "eltdx" and not (endpoint and secret)
    changed = (endpoint, secret) != admin.settings.parameters(kind)
    reason = "连接设置已保存，重启后生效" if changed else "必要设置未配置" if limited else "尚无可验证的连通证据"
    evidence = admin.observation(kind)
    if evidence and not limited and not changed:
        checked, ok = evidence
        return ServiceStatus(
            service=service,
            state="available" if ok else "failed",
            checked_at=checked,
            reason=None if ok else "最近读取失败",
        )
    return ServiceStatus(
        service=service,
        state="limited" if limited or changed else "unknown",
        checked_at=None,
        reason=reason,
    )


def _capability_service_status(
    admin: AdminState,
    service: Literal["sources", "market", "terminal"],
    legacy_kind: ConnectionId | None = None,
) -> ServiceStatus:
    if service == "market" and admin.market_status is not None:
        return admin.market_status()
    status = admin.plugins.capability_status(service)
    if status is not None:
        return status
    if service != "terminal" and legacy_kind is not None:
        return _legacy_connection_status(admin, service, legacy_kind)
    return admin.terminal.status()


def _collect_status(admin: AdminState) -> tuple[ServiceStatus, ...]:
    now = admin.clock.now()
    calendar = ServiceStatus(
        service="calendar",
        state=admin.calendar.trading_day(now.astimezone(BEIJING).date()),
        checked_at=now,
        reason=None,
    )
    return (
        _capability_service_status(admin, "sources", "gushi"),
        _capability_service_status(admin, "market", "eltdx"),
        calendar,
        _capability_service_status(admin, "terminal"),
        *admin.worker_status(),
    )


@router.get("/plugins", operation_id="list_plugins")
def list_plugins(admin: AdminDep) -> PluginsOverview:
    """
    列出全部已发现或已选用的插件、能力汇总及是否需要重启生效。
    """
    return admin.plugins.overview()


@router.put("/plugins/capabilities/{capability_id}", operation_id="select_capability_plugins")
def select_capability_plugins(
    admin: AdminDep,
    capability_id: str,
    body: SingleCapabilitySelection | MultipleCapabilitySelection,
) -> CapabilitySummaryView:
    """
    按能力选择策略保存选用插件；单选使用 plugin_id，多选使用 plugin_ids，重启后生效。
    """
    result = admin.plugins.select_capability(capability_id, body)
    admin.on_status_change()
    return result


@router.get("/plugins/{plugin_id}/config", operation_id="get_plugin_config")
def get_plugin_config(admin: AdminDep, plugin_id: str) -> PluginConfigView:
    """
    读取指定插件的配置字段定义、非敏感当前值与敏感项是否已设置状态；未选用插件也可读取。
    """
    return admin.plugins.config_view(plugin_id)


@router.put("/plugins/{plugin_id}/config", operation_id="save_plugin_config")
def save_plugin_config(admin: AdminDep, plugin_id: str, body: PluginConfigUpdate) -> PluginConfigView:
    """
    立即调用插件校验并保存共享配置；未提交或留空的敏感项保留原值，变更重启后生效。
    """
    result = admin.plugins.save_config(plugin_id, body.values)
    admin.on_status_change()
    return result


@router.delete("/plugins/{plugin_id}/secrets/{field_key}", operation_id="clear_plugin_secret")
def clear_plugin_secret(admin: AdminDep, plugin_id: str, field_key: str) -> PluginConfigView:
    """
    显式清空指定插件的一个敏感项字段；非敏感字段将被拒绝，变更重启后生效。
    """
    result = admin.plugins.clear_secret(plugin_id, field_key)
    admin.on_status_change()
    return result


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
