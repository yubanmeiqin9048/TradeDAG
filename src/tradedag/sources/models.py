from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from threading import Lock, RLock
from typing import Annotated, Literal, Protocol

from pydantic import Field
from tradedag_sdk.sources import ObservedMember, SourceObservation, SourceReadMode, SourceStrategy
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
    complete 才交付完整快照，零成员是成功空；pending 提供下一检查时刻及发布截止 cutoff，不交付部分名单。
    received_at 保留来源实际观测或生效时点；可重试错误在 problem 中说明，终止失败抛 Rejected。
    """

    plugin_id: str
    strategy_id: str
    trading_date: date
    status: Literal["complete", "pending"]
    members: tuple[Security, ...]
    received_at: datetime
    cutoff: datetime | None = None
    next_check_at: datetime | None = None
    snapshot_id: str | None = None
    problem: Problem | None = None


@dataclass(frozen=True)
class HistoricalSourceCoverage:
    """
    同一选股来源与外部策略在回测中的读取统计。每次读取只归入一种状态，含缓存命中和挂起后的重试。
    """

    plugin_id: Annotated[str, Field(description="选股来源插件标识")]
    strategy_id: Annotated[str, Field(description="外部策略标识")]
    strategy_name: Annotated[str, Field(description="读取时的策略名称，目录不可用时使用策略标识")]
    read_count: Annotated[int, Field(ge=1, description="来源节点实际读取次数，含缓存命中、重试和拒绝")]
    result_count: Annotated[int, Field(ge=0, description="已发布且含候选的完整历史快照次数")]
    empty_count: Annotated[int, Field(ge=0, description="已发布且明确为空的完整历史快照次数")]
    pending_count: Annotated[int, Field(ge=0, description="当前虚拟时刻尚未发布完整快照且无读取错误的次数")]
    missing_count: Annotated[
        int, Field(ge=0, description="时点策略报告历史缺数（missing_input、history_short 或 not_found）的次数")
    ]
    error_count: Annotated[int, Field(ge=0, description="其他读取错误或拒绝次数，含未授权的非时点目录近似")]
    approximate_count: Annotated[int, Field(ge=0, description="使用非时点目录近似取得完整名单的次数，含过滤后为空")]


type PublicationKey = tuple[str, str, str]


@dataclass(frozen=True)
class Publication:
    """
    选股来源在单个 `(plugin_id, 交易日, 策略)` 上的累计观测进度或完成快照。

    完成时分配 `snapshot_id` 并记录提供数据的 `plugin_id`；失败保留已有成员，
    `next_read_at` 限制重试频率，`cutoff` 记录尚未结束的来源发布截止时刻。
    历史时点快照由 `available_at` 决定可见起始时刻。
    """

    members: tuple[ObservedMember, ...]
    received_at: datetime | None
    next_read_at: datetime
    snapshot_id: str | None = None
    problem: Problem | None = None
    cutoff: datetime | None = None
    plugin_id: str = ""
    available_at: datetime | None = None


@dataclass(frozen=True)
class CachedSourceSnapshot:
    """
    已确认归档的单日时点选股完整响应；按 `(plugin_id, strategy_id, trading_date)` 索引，
    保留稳定 `snapshot_id`、当日可见起始时刻 `available_at` 与完整候选名单。
    """

    plugin_id: str
    strategy_id: str
    trading_date: date
    snapshot_id: str
    available_at: datetime
    members: tuple[Security, ...]


class SourceResponseStore(Protocol):
    """
    选股来源统一响应存储协议：分别维护已确认的时点终态响应与当日运行态进度，不触碰正式交易主库。
    """

    def get_snapshot(self, plugin_id: str, strategy_id: str, trading_date: date) -> CachedSourceSnapshot | None: ...

    def put_snapshot(self, snapshot: CachedSourceSnapshot) -> None: ...

    def get_progress(self, plugin_id: str, strategy_id: str, trading_date: date) -> Publication | None: ...

    def save_progress(self, plugin_id: str, strategy_id: str, trading_date: date, value: Publication) -> None: ...


class MemorySourceResponseStore:
    """
    线程安全的内存选股响应存储，供离线单元测试使用。
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._snapshots: dict[tuple[str, str, date], CachedSourceSnapshot] = {}
        self._progress: dict[tuple[str, str, date], Publication] = {}

    def get_snapshot(self, plugin_id: str, strategy_id: str, trading_date: date) -> CachedSourceSnapshot | None:
        """
        查询已归档的时点终态响应。
        """
        with self._lock:
            return self._snapshots.get((plugin_id, strategy_id, trading_date))

    def put_snapshot(self, snapshot: CachedSourceSnapshot) -> None:
        """
        写入或覆盖一条已确认的时点终态响应。
        """
        with self._lock:
            self._snapshots[(snapshot.plugin_id, snapshot.strategy_id, snapshot.trading_date)] = snapshot

    def get_progress(self, plugin_id: str, strategy_id: str, trading_date: date) -> Publication | None:
        """
        查询当日运行态观测进度或非时点快照。
        """
        with self._lock:
            return self._progress.get((plugin_id, strategy_id, trading_date))

    def save_progress(self, plugin_id: str, strategy_id: str, trading_date: date, value: Publication) -> None:
        """
        保存或更新当日运行态观测进度或非时点快照。
        """
        with self._lock:
            self._progress[(plugin_id, strategy_id, trading_date)] = value

    def clear(self) -> None:
        """
        清空全部内存响应记录。
        """
        with self._lock:
            self._snapshots.clear()
            self._progress.clear()


class EphemeralPublications:
    """
    试运行与回测专用的类型化临时进度叠层；隔离未完成观测进度，不写入持久化进度表。
    """

    def __init__(self, initial: dict[PublicationKey, Publication] | None = None) -> None:
        self._lock = Lock()
        self._entries: dict[PublicationKey, Publication] = dict(initial) if initial else {}

    def get(self, key: PublicationKey) -> Publication | None:
        """
        读取指定发布键在当前临时会话中的进度，不存在时返回 None。
        """
        with self._lock:
            return self._entries.get(key)

    def put(self, key: PublicationKey, state: Publication) -> None:
        """
        写入或更新指定发布键的临时进度。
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
    "CachedSourceSnapshot",
    "EphemeralPublications",
    "HistoricalSourceCoverage",
    "MemorySourceResponseStore",
    "ObservedMember",
    "Publication",
    "PublicationKey",
    "SourceObservation",
    "SourceReadMode",
    "SourceResponseStore",
    "SourceResult",
    "SourceStrategy",
    "Sources",
    "Strategy",
    "StrategyGroup",
]
