"""
工作台状态接口。
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter
from tradedag_sdk.terminal import TERMINAL_CAPABILITY_ID
from tradedag_sdk.types import BEIJING

from tradedag.http.core import UNREGISTERED_CAPABILITY_REASON, AdminDep, AdminState
from tradedag.trading.models import ServiceStatus, TerminalSessionStatus

router = APIRouter(prefix="/api/workbench", tags=["P08"])


def _capability_service_status(
    admin: AdminState,
    service: Literal["sources", "market", "terminal"],
) -> ServiceStatus:
    summary = admin.plugins.capability_summary(service)
    if summary is not None:
        terminal_session = (
            TerminalSessionStatus.model_validate(summary.terminal_session.model_dump())
            if service == TERMINAL_CAPABILITY_ID and summary.terminal_session is not None
            else None
        )
        return ServiceStatus(
            service=service,
            state=summary.service_state,
            checked_at=summary.checked_at,
            reason=summary.reason,
            plugin_state=summary.plugin_state,
            terminal_session=terminal_session,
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


@router.get("/status", operation_id="get_status")
def status(admin: AdminDep) -> tuple[ServiceStatus, ...]:
    """
    汇总选股来源、行情、交易日历、终端会话与后台工作线程的当前运行状态。
    """
    return _collect_status(admin)
