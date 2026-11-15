"""
核心发送放行与停止共享的最小同步合同，完整资源托管由程序装配承接。
"""

from enum import StrEnum
from typing import Protocol


class ExecutionMode(StrEnum):
    """
    装配显式指定模拟或生产，不能通过具体终端类型推定。
    """

    SIMULATION = "simulation"
    PRODUCTION = "production"


class SendGate(Protocol):
    """
    停止和放行用同一同步机制；已放行不承诺撤回，调用仍须可靠保存事实。
    """

    def stop(self) -> None:
        """
        禁止之后的发送放行。
        """
        ...

    def release(self) -> bool:
        """
        原子判断本次动作能否放行。
        """
        ...

    def is_set(self) -> bool:
        """
        供终端实际发送点复查停止状态。
        """
        ...
