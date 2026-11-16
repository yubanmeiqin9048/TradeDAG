"""
调度只读计划、可信轮次与独立持久设置；不携带实现数据库或执行器。
"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from contracts.configuration import ConfigurationSnapshot
from contracts.core import OperationRequest, TaskProgress
from contracts.management import AutomationChange, AutomationSettings, CommandResult, TimeRecoveryRequest
from contracts.recovery import AutomaticAuthorization


@dataclass(frozen=True)
class ScheduledTrigger:
    """
    一次未来格点及计划身份；epoch 在明确时间恢复后失效，代次分别属于买卖。
    """

    request: OperationRequest
    scheduled_at: datetime
    configuration_version: int
    generation: int
    epoch: int


@dataclass(frozen=True)
class TimePause:
    """
    clock/calendar 的独立持久暂停，不能由普通账户 resume 解除。
    """

    scope: str
    at: datetime
    reason: str


@dataclass(frozen=True)
class SchedulerAudit:
    """
    授权或时间恢复的不可变请求和结果，失败同样防重。
    """

    request: AutomationChange | TimeRecoveryRequest
    result: CommandResult
    at: datetime


@dataclass(frozen=True)
class SchedulerState:
    """
    原调度请求身份与时间审计只追加；计划本身为内存未来计划，不持久补跑。
    """

    settings: AutomationSettings = field(default_factory=AutomationSettings)
    pauses: tuple[TimePause, ...] = ()
    epoch: int = 0
    admissions: tuple[ScheduledTrigger, ...] = ()
    audits: tuple[SchedulerAudit, ...] = ()


@dataclass(frozen=True)
class ScheduleView:
    """
    当前配置、持仓池及授权只读视图；调度不读取任务实现存储。
    """

    at: datetime
    pools: tuple[ConfigurationSnapshot, ...]
    holding_pool_ids: tuple[str, ...]
    authorization: AutomaticAuthorization
    state: SchedulerState


class SchedulerCore(Protocol):
    """
    调度专用可信入口，不开放为客户端 trigger 参数。
    """

    def schedule_view(self) -> ScheduleView:
        """
        返回已提交计划依据，并检测运行墙钟相对单调钟跳变。
        """
        ...

    def submit_triggers(self, triggers: tuple[ScheduledTrigger, ...]) -> tuple[TaskProgress, ...]:
        """
        整轮可靠接收后才交给唯一核心队列，失效轮次不补跑。
        """
        ...
