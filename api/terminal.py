"""
终端会话接口。
"""

from fastapi import APIRouter

from api.dependencies import UNREGISTERED_CAPABILITY_REASON, AdminDep
from api.forms import TerminalRuntimeView
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from contracts.common import Problem, Rejected

router = APIRouter(prefix="/api/workbench", tags=["P08"])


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
