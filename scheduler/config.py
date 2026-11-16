"""
调度实现的固定分派周期，业务卖出设置仍由核心持久管理。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class SchedulerConfig:
    """
    高频分派只观察格点，不创建新的业务队列；原单查询固定每五秒。
    """

    dispatch_seconds: float = 0.1
