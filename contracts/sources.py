"""
选股来源的策略目录、候选快照与发布等待契约。
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Annotated, Literal, Protocol

from pydantic import Field

from .common import Problem, Security


@dataclass(frozen=True)
class ObservedMember:
    """
    来源累计的一只证券及其最初成功观测时刻；更新证券名称不改写首次时间。
    """

    security: Security
    first_seen_at: datetime


@dataclass(frozen=True)
class Strategy:
    """
    单个选股来源插件提供的一个外部策略。
    """

    plugin_id: Annotated[str, Field(description="选股来源插件标识")]
    strategy_id: Annotated[str, Field(description="外部策略标识")]
    name: Annotated[str, Field(description="策略显示名称")]


@dataclass(frozen=True)
class StrategyGroup:
    """
    按选股来源插件分组的策略目录；不可用插件保留分组及脱敏原因供界面提示。
    """

    plugin_id: Annotated[str, Field(description="选股来源插件标识")]
    plugin_name: Annotated[str, Field(description="选股来源插件显示名称")]
    available: Annotated[bool, Field(description="该来源插件当前运行态是否可用")]
    reason: Annotated[str | None, Field(description="插件不可用时的脱敏原因")] = None
    strategies: Annotated[tuple[Strategy, ...], Field(description="该插件提供的策略列表")] = ()


@dataclass(frozen=True)
class SourceResult:
    """
    ready 才交付完整快照，零成员是成功空；pending 提供下一检查时刻及截止，不交付部分名单。
    received_at 保留来源实际观测时点；可重试错误在 problem 中说明，终止失败抛 Rejected。
    """

    plugin_id: str
    strategy_id: str
    trading_date: date
    status: Literal["ready", "pending"]
    members: tuple[Security, ...]
    received_at: datetime
    deadline: datetime | None = None
    next_check_at: datetime | None = None
    snapshot_id: str | None = None
    problem: Problem | None = None


class Sources(Protocol):
    """
    汇总选股来源的策略目录与完整快照。工作流按返回的期限和下次检查时刻推进本轮。
    """

    def strategies(self) -> tuple[Strategy, ...]: ...
    def strategy_groups(self) -> tuple[StrategyGroup, ...]: ...
    def candidates(self, plugin_id: str, strategy_id: str, trading_date: date, deadline: datetime) -> SourceResult: ...

    def candidates_ephemeral(
        self,
        plugin_id: str,
        strategy_id: str,
        trading_date: date,
        deadline: datetime,
        ephemeral: dict[object, object],
    ) -> SourceResult:
        """
        读取候选快照并将未完成进度限制在调用方提供的临时状态中。
        """
        ...
