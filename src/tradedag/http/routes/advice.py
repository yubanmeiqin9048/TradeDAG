"""
仓位建议能力只读查询路由：返回当前插件选用状态与当日外部建议仓位快照。
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from tradedag_sdk.types import BEIJING, Clock, Problem, Rejected

from tradedag.advice import AdviceCapabilityStatus, AdviceRouter, AdviceService
from tradedag.http.forms import TodayPositionAdvice


async def _advice(request: Request) -> AdviceService | AdviceRouter | None:
    return getattr(request.app.state, "advice", None)


async def _clock(request: Request) -> Clock:
    return request.app.state.clock


type AdviceDep = Annotated[AdviceService | AdviceRouter | None, Depends(_advice)]
type ClockDep = Annotated[Clock, Depends(_clock)]

router = APIRouter(prefix="/api/workbench", tags=["P02"])


@router.get("/advice/today", operation_id="get_today_position_advice")
def get_today_position_advice(advice: AdviceDep, clock: ClockDep) -> TodayPositionAdvice:
    """
    返回当前仓位建议插件选用状态及北京时间当日外部建议仓位读数；未选插件、不可用或读取失败时返回结构化状态而非 500。
    """
    now = clock.now()
    today = now.astimezone(BEIJING).date()
    if advice is None:
        return TodayPositionAdvice(
            status=AdviceCapabilityStatus(
                selected=False,
                available=False,
                reason="未选用仓位建议插件",
            ),
            trading_date=today,
            read_status="unselected",
        )
    cap_status = advice.status()
    if not cap_status.selected:
        return TodayPositionAdvice(
            status=cap_status,
            trading_date=today,
            read_status="unselected",
        )
    if not cap_status.available:
        return TodayPositionAdvice(
            status=cap_status,
            trading_date=today,
            read_status="unavailable",
            problem=Problem("read_failed", cap_status.reason or "仓位建议插件不可用"),
        )
    try:
        result = advice.read(today, now + timedelta(seconds=5))
    except Rejected as exc:
        return TodayPositionAdvice(
            status=advice.status(),
            trading_date=today,
            read_status="failed",
            problem=exc.problem,
        )
    return TodayPositionAdvice(
        status=advice.status(),
        trading_date=result.trading_date,
        read_status=result.status,
        position_pct=result.position_pct,
        snapshot_id=result.snapshot_id,
        available_at=result.available_at,
        received_at=result.received_at,
        next_check_at=result.next_check_at,
        deadline=result.deadline,
        problem=result.problem,
    )
