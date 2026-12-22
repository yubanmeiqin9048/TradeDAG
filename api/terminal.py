"""
终端会话接口；终端运行态查询由通用插件接口 GET /plugins 提供，此处仅保留主动连接命令。
"""

from fastapi import APIRouter

from api.dependencies import UNREGISTERED_CAPABILITY_REASON, AdminDep
from app.plugin_admin import CapabilitySummaryView
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from contracts.common import Problem, Rejected

router = APIRouter(prefix="/api/workbench", tags=["P08"])


@router.post("/terminal/connect", operation_id="connect_terminal")
def connect_terminal(admin: AdminDep) -> CapabilitySummaryView:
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
    summary = admin.plugins.capability_summary(TERMINAL_CAPABILITY_ID)
    if summary is None:
        raise Rejected(Problem("blocked", UNREGISTERED_CAPABILITY_REASON))
    return summary
