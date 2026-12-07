"""
工作台宿主管理接口。配置视图仅表示已保存，不将其解释成连通或账户证据。
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request

from app.plugin_admin import PluginAdmin
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from contracts.common import Clock, Page, Problem, Rejected
from contracts.ledger import AccountReconciliation
from management.workbench_forms import (
    Backup,
    BackupEntry,
    CapabilitySummaryView,
    MultipleCapabilitySelection,
    PluginConfigUpdate,
    PluginConfigView,
    PluginsOverview,
    Restored,
    RestoreTarget,
    ServiceStatus,
    SingleCapabilitySelection,
    TerminalRuntimeView,
)
from market.calendar import XshgCalendar
from market.source_service import BEIJING
from storage.workbench_backups import Backups


@dataclass(frozen=True)
class AdminState:
    """
    宿主管理路由所需的运行态依赖，挂载于 `app.state.admin`。
    """

    backups: Backups
    calendar: XshgCalendar
    clock: Clock
    worker_status: Callable[[], tuple[ServiceStatus, ...]]
    plugins: PluginAdmin
    reconcile: Callable[[], AccountReconciliation]
    on_status_change: Callable[[], None] = lambda: None


async def _admin(request: Request) -> AdminState:
    return request.app.state.admin


type AdminDep = Annotated[AdminState, Depends(_admin)]

router = APIRouter(prefix="/api/workbench", tags=["P08"])

UNREGISTERED_CAPABILITY_REASON = "能力尚未在当前宿主注册"


def _capability_service_status(
    admin: AdminState,
    service: Literal["sources", "market", "terminal"],
) -> ServiceStatus:
    summary = admin.plugins.capability_summary(service)
    if summary is not None:
        return ServiceStatus(
            service=service,
            state=summary.service_state,
            checked_at=summary.checked_at,
            reason=summary.reason,
            plugin_state=summary.plugin_state,
        )
    return ServiceStatus(
        service=service,
        state="limited",
        checked_at=None,
        reason=UNREGISTERED_CAPABILITY_REASON,
        plugin_state="unselected",
    )


def _collect_status(admin: AdminState) -> tuple[ServiceStatus, ...]:
    now = admin.clock.now()
    calendar = ServiceStatus(
        service="calendar",
        state=admin.calendar.trading_day(now.astimezone(BEIJING).date()),
        checked_at=now,
        reason=None,
    )
    return (
        _capability_service_status(admin, "sources"),
        _capability_service_status(admin, "market"),
        calendar,
        _capability_service_status(admin, TERMINAL_CAPABILITY_ID),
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


@router.get("/terminal", operation_id="get_terminal")
def get_terminal(admin: AdminDep) -> TerminalRuntimeView:
    """
    读取当前终端运行态会话与核验结果；插件选择与配置在通用插件接口中管理。
    """
    summary = admin.plugins.capability_summary(TERMINAL_CAPABILITY_ID)
    if summary is None:
        return TerminalRuntimeView(
            plugin_id=None,
            plugin_name=None,
            plugin_version=None,
            session_ready=False,
            state="limited",
            reason=UNREGISTERED_CAPABILITY_REASON,
            checked_at=None,
            restart_required=False,
        )
    plugin_id = summary.active_selection[0] if summary.active_selection else None
    record = admin.plugins.manager.record(plugin_id) if plugin_id is not None else None
    return TerminalRuntimeView(
        plugin_id=plugin_id,
        plugin_name=record.name if record is not None else None,
        plugin_version=record.version if record is not None else None,
        session_ready=summary.plugin_state == "available",
        state=summary.service_state,
        reason=summary.reason,
        checked_at=summary.checked_at,
        restart_required=summary.restart_required,
    )


@router.post("/terminal/connect", operation_id="connect_terminal")
def connect_terminal(admin: AdminDep) -> TerminalRuntimeView:
    """
    使用当前启动会话连接或重连已登录终端，并核验原账户身份。
    """
    if admin.plugins.manager.capability_restart_required(TERMINAL_CAPABILITY_ID):
        raise Rejected(Problem("blocked", "终端配置已改变，请重启工作台后连接"))
    result = admin.reconcile()
    admin.on_status_change()
    if result.checks.identity.state != "verified":
        code = "blocked" if result.checks.identity.state == "failed" else "read_failed"
        reason = result.checks.identity.reason if code == "blocked" else result.checks.activity.reason
        raise Rejected(Problem(code, reason or "未能核验终端账户"))
    return get_terminal(admin)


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
