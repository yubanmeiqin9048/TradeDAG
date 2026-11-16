"""
运行级墙钟跳变检测与持久时间恢复，普通校时不能自动解除暂停。
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta, timezone
from threading import RLock

from contracts.common import Clock
from contracts.errors import ContractViolation, RequestConflict, StorageUnavailable
from contracts.management import CommandResult, TimeRecoveryRequest
from contracts.scheduler import SchedulerAudit, TimePause
from contracts.storage import CommitOutcome, Storage

BEIJING = timezone(timedelta(hours=8))


class TimeSafety:
    """
    anchor 仅在进程中使用，clock/calendar 暂停与核对审计可靠持久保存。
    """

    def __init__(self, storage: Storage, clock: Clock, verify: Callable[[TimeRecoveryRequest], None]) -> None:
        self._storage, self._clock, self._verify = storage, clock, verify
        self._anchor = (clock.now(), clock.monotonic())
        self._lock = RLock()

    def check(self) -> bool:
        """
        偏差绝对值超过三十秒或单调钟回退即持久暂停；恰三十秒不触发。
        """
        with self._lock:
            now, tick = self._clock.now(), self._clock.monotonic()
            wall, mono = self._anchor
            deviation = (now - wall).total_seconds() - (tick - mono)
            with self._storage.transaction() as transaction:
                state = transaction.get_scheduler()
                if tick < mono or abs(deviation) > 30:
                    if not any(item.scope == "clock" for item in state.pauses):
                        transaction.put_scheduler(
                            replace(
                                state,
                                pauses=(
                                    *state.pauses,
                                    TimePause(
                                        "clock", now, "墙钟相对单调钟跳变超过三十秒或单调钟回退，请明确核对恢复。"
                                    ),
                                ),
                            )
                        )
                        if transaction.commit() != CommitOutcome.COMMITTED:
                            raise StorageUnavailable("时间暂停未可靠保存，停止本次交易。")
                    return False
                self._anchor = (now, tick)
                return not state.pauses

    def pause_calendar(self, reason: str) -> None:
        """
        日历冲突持久保存为独立范围，来源回原值不会自行清除。
        """
        with self._storage.transaction() as transaction:
            state = transaction.get_scheduler()
            if any(item.scope == "calendar" for item in state.pauses):
                return
            transaction.put_scheduler(
                replace(state, pauses=(*state.pauses, TimePause("calendar", self._clock.now(), reason)))
            )
            if transaction.commit() != CommitOutcome.COMMITTED:
                raise StorageUnavailable("日历暂停未可靠保存。")

    def recover(self, request: TimeRecoveryRequest) -> CommandResult:
        """
        本次日期、阶段与完整覆盖重验后，只解除请求范围并使旧轮次 epoch 失效。
        """
        with self._lock:
            with self._storage.transaction() as transaction:
                state = transaction.get_scheduler()
                original = next((item for item in state.audits if item.request.request_id == request.request_id), None)
            if original:
                if original.request != request:
                    raise RequestConflict("恢复标识已有不同核对依据。")
                return original.result
            try:
                if request.scope not in ("clock", "calendar") or not request.request_id or not request.source.strip():
                    raise ContractViolation("请提供明确的时间范围与日期、阶段核对依据。")
                if request.confirmed_date != self._clock.now().astimezone(BEIJING).date():
                    raise ContractViolation("核对日期不是当前北京自然日。")
                self._verify(request)
                result = CommandResult(
                    "passed", "时间范围已明确恢复；未来计划重新锚定，旧轮次不补跑，自动授权保持原状态。"
                )
            except StorageUnavailable:
                raise
            except Exception:  # noqa: BLE001 — 外部日历或规则能力失败也须可靠保存脱敏失败审计。
                result = CommandResult("failed", "时间恢复未通过：当前北京日期、阶段或完整日历覆盖尚未确认。")
            with self._storage.transaction() as transaction:
                state = transaction.get_scheduler()
                if result.status == "passed":
                    state = replace(
                        state,
                        pauses=tuple(item for item in state.pauses if item.scope != request.scope),
                        epoch=state.epoch + 1,
                    )
                transaction.put_scheduler(
                    replace(state, audits=(*state.audits, SchedulerAudit(request, result, self._clock.now())))
                )
                if transaction.commit() != CommitOutcome.COMMITTED:
                    raise StorageUnavailable("时间恢复结果未可靠保存，暂停不得视为解除。")
            if result.status == "passed":
                self._anchor = (self._clock.now(), self._clock.monotonic())
            return result
