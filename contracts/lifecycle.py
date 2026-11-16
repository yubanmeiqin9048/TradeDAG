"""
核心发送放行与停止共享的最小同步合同，完整资源托管由程序装配承接。
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from contracts.common import Deadline
from contracts.market import BaoStockQuota, MarketCacheReader, MarketCacheWriter
from contracts.storage import AcceptanceStorage, Storage


class RuntimeStorage(Storage, AcceptanceStorage, MarketCacheReader, MarketCacheWriter, BaoStockQuota, Protocol):
    """
    运行存储承接交易和独立验收；关闭只由运行层在全部使用者退出后调用。
    """

    def close(self) -> None:
        """
        实际释放存储资源，可重复调用。
        """
        ...


@dataclass(frozen=True)
class RuntimeStatus:
    """
    在途与清理失败均不表示安全关闭；错误只包含脱敏阶段说明。
    """

    state: str
    management_available: bool
    unfinished: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()


class TriggerService(Protocol):
    """
    调度只产生触发；装配在恢复与核心开放后才显式启动。
    """

    def start(self) -> None:
        """
        启动未来触发，不补跑旧计划。
        """
        ...

    def close(self, deadline: Deadline) -> bool:
        """
        停止触发并报告实际后台是否已退出。
        """
        ...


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
