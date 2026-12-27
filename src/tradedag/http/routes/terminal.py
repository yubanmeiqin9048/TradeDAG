"""
终端会话接口；终端运行态查询由通用插件接口 GET /plugins 提供，此处仅保留主动连接命令。
"""

from __future__ import annotations

from fastapi import APIRouter
from tradedag_sdk.terminal import TERMINAL_CAPABILITY_ID
from tradedag_sdk.types import Problem, Rejected

from tradedag.http.core import UNREGISTERED_CAPABILITY_REASON, AdminDep
from tradedag.plugin_host.admin import CapabilitySummaryView

router = APIRouter(prefix="/api/workbench", tags=["P08"])


@router.post("/terminal/connect", operation_id="connect_terminal")
def connect_terminal(admin: AdminDep) -> CapabilitySummaryView:
    """
    使用当前生效的终端会话连接或重连已登录终端，核验原账户身份并执行完整账户核对。
    身份不符返回 409，终端未登录或不可用返回 503；身份已通过但完整核对失败时返回 200 并标记 orders_blocked。
    """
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
