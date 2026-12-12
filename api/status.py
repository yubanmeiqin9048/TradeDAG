"""
工作台状态接口。
"""

from typing import Literal

from fastapi import APIRouter

from api.dependencies import UNREGISTERED_CAPABILITY_REASON, AdminDep, AdminState
from app.plugin_api.terminal import TERMINAL_CAPABILITY_ID
from contracts.workbench import ServiceStatus
from market.source_service import BEIJING

router = APIRouter(prefix="/api/workbench", tags=["P08"])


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


@router.get("/status", operation_id="get_status")
def status(admin: AdminDep) -> tuple[ServiceStatus, ...]:
    return _collect_status(admin)


@router.post("/status/refresh", operation_id="refresh_status")
def refresh_status(admin: AdminDep) -> tuple[ServiceStatus, ...]:
    result = _collect_status(admin)
    admin.on_status_change()
    return result
