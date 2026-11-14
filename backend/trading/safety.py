"""
新委托及撤单共用的时间可信性门禁和明确恢复记录。
"""

import time
from datetime import date, datetime, timedelta
from threading import RLock
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from trading.market_data import CalendarService, Clock, SourceError
from trading.models import (
    CalendarCache,
    ReconciliationRecord,
    SourceState,
    TradingPause,
)
from trading.phases import trading_phase
from trading.quotes import MonotonicClock


class TimeRecoveryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    request_id: str = Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9_.:-]+$")
    scope: Literal["clock", "calendar"]
    confirmed_date: date
    confirmed_phase: str
    source: str = Field(min_length=1, max_length=500)


class TimeSafety:
    def __init__(
        self,
        engine: Engine,
        calendar: CalendarService,
        clock: Clock,
        monotonic: MonotonicClock = time.monotonic,
    ) -> None:
        self.engine, self.calendar, self.clock, self.monotonic = (
            engine,
            calendar,
            clock,
            monotonic,
        )
        self.lock = RLock()
        self._anchor = (clock(), monotonic())

    def check(self, *, cancel: bool = False, cached: bool = False) -> None:
        with self.lock, Session(self.engine) as session:
            now, tick = self.clock(), self.monotonic()
            wall, mono = self._anchor
            deviation = (now - wall).total_seconds() - (tick - mono)
            if tick < mono or abs(deviation) > 30:
                session.merge(
                    TradingPause(
                        scope="clock",
                        message="系统时间相对单调时钟明显前跳或回拨（超过30秒）；纠正核对后明确恢复。",
                        updated_at=now.isoformat(),
                    )
                )
                session.commit()
            else:
                self._anchor = (now, tick)
            for scope in ("clock", "calendar"):
                pause = session.get(TradingPause, scope)
                if pause is not None:
                    raise SourceError(f"{scope}_paused", pause.message)
            if cached:
                row = session.get(CalendarCache, self.calendar.today().isoformat())
                state = session.get(SourceState, "calendar")
                if (
                    row is None
                    or not row.is_trading_day
                    or state
                    and state.conflict
                    or not timedelta(0)
                    <= now - datetime.fromisoformat(row.fetched_at)
                    <= timedelta(hours=24)
                ):
                    raise SourceError(
                        "date_invalid",
                        "发送边界无法确认当天有效日历；结束旧动作后重新检查。",
                    )
        if not cached:
            current = self.calendar.current_trading_date()
            if current.state != "valid":
                raise SourceError("date_invalid", current.message)
        stage = trading_phase(self.clock())
        if not (stage.can_cancel if cancel else stage.can_send):
            raise SourceError(
                "phase_cancel_blocked" if cancel else "phase_send_blocked",
                "当前北京时间阶段不允许撤单。"
                if cancel
                else "当前北京时间阶段不允许发送买卖委托。",
            )

    def report_calendar_adjustment(self, source: str) -> None:
        with self.lock, Session(self.engine) as session:
            session.merge(
                TradingPause(
                    scope="calendar",
                    message=f"已知交易日或时段临时调整，等待规则核对和明确恢复：{source}",
                    updated_at=self.clock().isoformat(),
                )
            )
            session.commit()

    def resume(self, request: TimeRecoveryRequest) -> dict[str, Any]:
        payload = request.model_dump_json()
        with Session(self.engine) as session:
            previous = session.get(ReconciliationRecord, request.request_id)
            if previous is not None:
                if previous.evidence != payload:
                    raise SourceError("request_conflict", "恢复标识已有不同核对证据。")
                return {"status": previous.status, "message": previous.message}
            try:
                if not request.source.strip():
                    raise SourceError(
                        "evidence_missing", "请填写日期、阶段及规则核对依据。"
                    )
                if (
                    request.confirmed_date != self.calendar.today()
                    or request.confirmed_phase != trading_phase(self.clock()).name
                ):
                    raise SourceError(
                        "confirmation_mismatch", "核对日期或当前北京时间阶段不一致。"
                    )
                result = (
                    self.calendar.reconcile()
                    if request.scope == "calendar"
                    else self.calendar.calendar(
                        request.confirmed_date, request.confirmed_date, refresh=True
                    )
                )
                if result.state != "valid":
                    raise SourceError("calendar_invalid", result.message)
                state = session.get(SourceState, "calendar")
                if state and state.conflict:
                    raise SourceError(
                        "calendar_conflict", "日期冲突须在日历范围明确核对恢复。"
                    )
                pause = session.get(TradingPause, request.scope)
                if pause is not None:
                    session.delete(pause)
                if request.scope == "clock":
                    self._anchor = (self.clock(), self.monotonic())
                status, message = (
                    "passed",
                    "时间范围已核对并明确恢复；自动开关保持原状态，不补跑旧动作。",
                )
            except SourceError as exc:
                session.rollback()
                status, message = "failed", f"时间恢复未通过：{exc}"
            session.add(
                ReconciliationRecord(
                    request_id=request.request_id,
                    order_id=None,
                    scope=request.scope,
                    evidence=payload,
                    status=status,
                    message=message,
                    created_at=self.clock().isoformat(),
                )
            )
            session.commit()
            return {"status": status, "message": message}
