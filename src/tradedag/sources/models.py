from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from threading import Lock
from typing import Annotated, Literal, Protocol

from pydantic import Field
from tradedag_sdk.sources import ObservedMember, SourceObservation, SourceStrategy
from tradedag_sdk.types import Problem, Security


@dataclass(frozen=True)
class Strategy:
    """
    单个选股来源插件提供的一个外部策略。
    """

    plugin_id: Annotated[str, Field(description="选股来源插件标识")]
    strategy_id: Annotated[str, Field(description="外部策略标识")]
    name: Annotated[str, Field(description="策略显示名称")]
    point_in_time: Annotated[
        bool,
        Field(description="是否支持按历史交易日与业务评估时点还原当日候选；仅提供当前最新目录或板块成分时为 False"),
    ] = True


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


type PublicationKey = tuple[str, str, str, str]


@dataclass(frozen=True)
class Publication:
    """
    选股来源在单个 `(plugin_id, 配置摘要, 交易日, 策略)` 上的累计观测进度或完成快照。

    完成时分配 `snapshot_id` 并记录提供数据的 `plugin_id`；失败保留已有成员，
    `next_read_at` 限制重试频率，`cutoff` 记录尚未结束的来源发布截止时刻。
    """

    members: tuple[ObservedMember, ...]
    received_at: datetime | None
    next_read_at: datetime
    snapshot_id: str | None = None
    problem: Problem | None = None
    cutoff: datetime | None = None
    plugin_id: str = ""


class EphemeralPublications:
    """
    试运行专用的类型化来源发布进度叠层；隔离未完成观测进度，绝不写入正式持久化表。
    """

    def __init__(self, initial: dict[PublicationKey, Publication] | None = None) -> None:
        self._lock = Lock()
        self._entries: dict[PublicationKey, Publication] = dict(initial) if initial else {}

    def get(self, key: PublicationKey) -> Publication | None:
        """
        读取指定发布键在当前试运行会话中的临时进度，不存在时返回 None。
        """
        with self._lock:
            return self._entries.get(key)

    def put(self, key: PublicationKey, state: Publication) -> None:
        """
        写入或更新指定发布键的试运行临时进度。
        """
        with self._lock:
            self._entries[key] = state

    def clone(self) -> EphemeralPublications:
        """
        复制当前临时进度叠层，供连续试运行快照隔离使用。
        """
        with self._lock:
            return EphemeralPublications(self._entries)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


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
        ephemeral: EphemeralPublications,
    ) -> SourceResult:
        """
        读取候选快照并将未完成进度限制在调用方提供的类型化临时叠层中。
        """
        ...


__all__ = [
    "EphemeralPublications",
    "ObservedMember",
    "Publication",
    "PublicationKey",
    "SourceObservation",
    "SourceResult",
    "SourceStrategy",
    "Sources",
    "Strategy",
    "StrategyGroup",
]
