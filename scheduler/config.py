"""
调度实现的固定分派周期，业务卖出设置仍由核心持久管理。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SchedulerConfig:
    """
    分派完成后至少等待指定秒数；只观察未来格点，原单查询固定每五秒。
    """

    dispatch_seconds: float = 0.1
