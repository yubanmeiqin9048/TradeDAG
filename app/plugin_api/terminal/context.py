"""
宿主提供的截止时间与发送许可，终端能力实现须在实际发送点调用 before_send。
"""

from collections.abc import Callable
from threading import Lock

from ..plugin import Clock
from .models import TerminalCall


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
    底层通过 before_send 提交原生命令；同一截止时间贯穿所有窗口操作。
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
        发送前检查截止时间、核心停止信号及会话关闭状态。
        """
        if self.remaining() <= 0 or (self.call.stop is not None and self.call.stop.is_set()) or not self.guard():
            raise BeforeSendError("截止时间已到或已停止，尚未发送。")

    def before_send(self, dispatch: Callable[[], None], *, verify_identity: Callable[[], None] | None = None) -> None:
        """
        在宿主只读许可复查和窗口身份核验全部通过后，无锁标记发送点并调用原生发送；回显等待应在本方法返回后进行。

        :param dispatch: 只执行实际发送的同步操作，不等待命令回显或券商处理。
        :param verify_identity: 实际发送窗口身份核验回调；在不持有数据库锁的条件下调用，通过后宿主再次复查发送许可再执行 `dispatch`。
        :raises BeforeSendError: 超时、停止或许可撤销；跨过发送点后仍须独立核对结果。
        """
        with self._lock:
            if self._dispatched:
                raise RuntimeError("同一次调用不能再次申请发送许可。")
            if self._expired:
                raise BeforeSendError("等待期限已到，尚未发送。")
        self.check()
        if self.call.permit_send is not None:
            self.call.permit_send()
        if verify_identity is not None:
            verify_identity()
            self.check()
            if self.call.permit_send is not None:
                self.call.permit_send()
        with self._lock:
            self.check()
            if self._expired:
                raise BeforeSendError("等待期限已到，尚未发送。")
            if self._dispatched:
                raise RuntimeError("同一次调用不能再次申请发送许可。")
            self._dispatched = True
        if self.call.on_dispatch is not None:
            self.call.on_dispatch()
        dispatch()

    def expire(self) -> bool:
        """
        取消尚未跨过发送点的许可，原子返回此前是否已经可能发送。
        """
        with self._lock:
            self._expired = True
            return self._dispatched
