"""
同步核心与停止共用的发送边界，不构造后台线程或程序资源托管器。
"""

from threading import Lock


class SynchronizedSendGate:
    """
    停止先发生则零放行；放行先发生的动作由调用方继续可靠记录与托管。
    """

    def __init__(self) -> None:
        self._lock = Lock()
        self._stopped = False

    def stop(self) -> None:
        """
        同步封住后续动作，可重复调用。
        """
        with self._lock:
            self._stopped = True

    def release(self) -> bool:
        """
        与 stop 共用锁的原子放行点。
        """
        with self._lock:
            return not self._stopped

    def is_set(self) -> bool:
        """
        返回已停止状态供终端复查。
        """
        with self._lock:
            return self._stopped
