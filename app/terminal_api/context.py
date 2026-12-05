"""
宿主提供的截止时间与发送许可，驱动在实际发送点调用 before_send。
"""

from collections.abc import Callable
from threading import Lock

from .models import TerminalCall
from .plugin import Clock


class BeforeSendError(RuntimeError):
    """
    有发送点前的可靠证据，可确定本次尚未发送。
    """


class AccountIdentityError(BeforeSendError):
    """
    终端账户或原始日期核验不符，不得作为短时读取故障重试固定计划。
    """


class CommandContext:
    """
    底层在 Enter 前调用 before_send；同一截止时间贯穿所有窗口操作。
    """

    def __init__(self, call: TerminalCall, clock: Clock, guard: Callable[[], bool]) -> None:
        self.call, self.clock, self.guard = call, clock, guard
        self._lock = Lock()
        self._dispatched = False
        self._expired = False

    @property
    def dispatched(self) -> bool:
        """
        仅当底层已获准跨发送点时为真。
        """
        with self._lock:
            return self._dispatched

    def remaining(self) -> float:
        """
        返回同一总预算剩余秒数，不延长底层分段等待。
        """
        return max(0.0, self.call.deadline - self.clock.monotonic())

    def check(self) -> None:
        """
        发送前检查截止时间、核心停止信号及终端关闭状态。
        """
        if self.remaining() <= 0 or (self.call.stop is not None and self.call.stop.is_set()) or not self.guard():
            raise BeforeSendError("截止时间已到或已停止，尚未发送。")

    def before_send(self, verify_identity: Callable[[], None] | None = None) -> None:
        """
        底层即将发 Enter 时调用；可先核验已打开窗口的账户身份，此后异常不能宣称未发。
        """
        if verify_identity is not None:
            verify_identity()
        if self.call.permit_send is None:
            self._dispatch()
        else:
            self.call.permit_send(self._dispatch)

    def _dispatch(self) -> None:
        with self._lock:
            self.check()
            if self._expired:
                raise BeforeSendError("等待期限已到，尚未发送。")
            if self._dispatched:
                raise RuntimeError("同一次调用不能再次申请发送许可。")
            self._dispatched = True

    def expire(self) -> bool:
        """
        取消尚未跨过发送点的许可，原子返回此前是否已经可能发送。
        """
        with self._lock:
            self._expired = True
            return self._dispatched
