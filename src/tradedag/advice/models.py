from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from threading import Lock, RLock
from typing import Annotated, Literal, Protocol

from pydantic import Field
from tradedag_sdk.advice import AdviceReadMode, PositionAdviceObservation
from tradedag_sdk.types import Problem

type AdviceProgressKey = tuple[str, str]


@dataclass(frozen=True)
class CachedAdviceSnapshot:
    """
    已确认归档的单日时点仓位建议完整响应；按 `(plugin_id, trading_date)` 索引，
    保留稳定 `snapshot_id`、生效可见时刻 `available_at` 与目标仓位比例 `position_pct`（`[0, 1]` 闭区间）。
    """

    plugin_id: str
    trading_date: date
    snapshot_id: str
    available_at: datetime
    position_pct: Decimal


@dataclass(frozen=True)
class AdviceProgress:
    """
    仓位建议在单个 `(plugin_id, 交易日)` 上的运行态进度或完成快照。

    完成时分配 `snapshot_id`、记录 `position_pct` 与 `available_at`；失败时保留上次观测上下文，
    `next_read_at` 控制下次重试时刻，`cutoff` 记录来源声明的发布截止时刻。
    """

    position_pct: Decimal | None
    received_at: datetime | None
    next_read_at: datetime
    available_at: datetime | None = None
    snapshot_id: str | None = None
    problem: Problem | None = None
    cutoff: datetime | None = None
    plugin_id: str = ""


@dataclass(frozen=True)
class AdviceResult:
    """
    仓位建议读取结果。

    status 为 `"complete"` 时交付有效仓位比例 `position_pct`（`0 <= pct <= 1`）与 `snapshot_id`；
    status 为 `"pending"` 时不交付未确认仓位，通过 `next_check_at` 与 `deadline` 提示后续检查，
    可重试故障在 `problem` 中说明，不可恢复失败抛 `Rejected`。
    """

    status: Literal["complete", "pending"]
    plugin_id: str
    trading_date: date
    position_pct: Decimal | None
    snapshot_id: str | None
    received_at: datetime
    available_at: datetime | None = None
    next_check_at: datetime | None = None
    deadline: datetime | None = None
    problem: Problem | None = None


@dataclass(frozen=True)
class AdviceCapabilityStatus:
    """
    仓位建议能力的只读运行状态快照，供宿主状态查询与展示使用。
    """

    selected: Annotated[bool, Field(description="是否已选用仓位建议插件")]
    available: Annotated[bool, Field(description="当前选用的仓位建议插件是否可用")]
    plugin_id: Annotated[str | None, Field(description="当前选用的仓位建议插件标识")] = None
    plugin_name: Annotated[str | None, Field(description="当前选用的仓位建议插件显示名称")] = None
    point_in_time: Annotated[
        bool | None,
        Field(description="当前仓位建议插件是否支持历史时点还原；未选用或不可用时为空"),
    ] = None
    reason: Annotated[str | None, Field(description="未选用或插件不可用时的脱敏说明")] = None
    last_checked_at: Annotated[datetime | None, Field(description="最近一次外部读取完成时刻")] = None
    last_ok: Annotated[bool | None, Field(description="最近一次外部读取是否成功")] = None


class AdviceResponseStore(Protocol):
    """
    仓位建议统一响应存储协议：分别维护已确认的时点终态快照与当日运行态进度，不触碰正式交易主库。
    """

    def get_advice_snapshot(self, plugin_id: str, trading_date: date) -> CachedAdviceSnapshot | None: ...

    def put_advice_snapshot(self, snapshot: CachedAdviceSnapshot) -> None: ...

    def get_advice_progress(self, plugin_id: str, trading_date: date) -> AdviceProgress | None: ...

    def save_advice_progress(self, plugin_id: str, trading_date: date, value: AdviceProgress) -> None: ...


class MemoryAdviceResponseStore:
    """
    线程安全的内存仓位建议响应存储，供离线单元测试使用。
    """

    def __init__(self) -> None:
        self._lock = RLock()
        self._snapshots: dict[tuple[str, date], CachedAdviceSnapshot] = {}
        self._progress: dict[tuple[str, date], AdviceProgress] = {}

    def get_advice_snapshot(self, plugin_id: str, trading_date: date) -> CachedAdviceSnapshot | None:
        """
        查询已归档的时点终态仓位建议快照。
        """
        with self._lock:
            return self._snapshots.get((plugin_id, trading_date))

    def put_advice_snapshot(self, snapshot: CachedAdviceSnapshot) -> None:
        """
        保存或覆盖单条已确认的时点终态仓位建议快照。
        """
        with self._lock:
            self._snapshots[(snapshot.plugin_id, snapshot.trading_date)] = snapshot

    def get_advice_progress(self, plugin_id: str, trading_date: date) -> AdviceProgress | None:
        """
        查询当日运行态仓位建议进度或非时点快照。
        """
        with self._lock:
            return self._progress.get((plugin_id, trading_date))

    def save_advice_progress(self, plugin_id: str, trading_date: date, value: AdviceProgress) -> None:
        """
        保存或更新当日运行态仓位建议进度或非时点快照。
        """
        with self._lock:
            self._progress[(plugin_id, trading_date)] = value

    def clear(self) -> None:
        """
        清空全部内存仓位建议记录。
        """
        with self._lock:
            self._snapshots.clear()
            self._progress.clear()


class EphemeralAdviceProgress:
    """
    试运行与回测专用的仓位建议临时进度叠层；隔离未完成观测进度，不写入持久化进度表。
    """

    def __init__(self, initial: dict[AdviceProgressKey, AdviceProgress] | None = None) -> None:
        self._lock = Lock()
        self._entries: dict[AdviceProgressKey, AdviceProgress] = dict(initial) if initial else {}

    def get(self, key: AdviceProgressKey) -> AdviceProgress | None:
        """
        读取指定键在当前临时会话中的进度，不存在时返回 None。
        """
        with self._lock:
            return self._entries.get(key)

    def put(self, key: AdviceProgressKey, state: AdviceProgress) -> None:
        """
        写入或更新指定键的临时进度。
        """
        with self._lock:
            self._entries[key] = state

    def clone(self) -> EphemeralAdviceProgress:
        """
        复制当前临时进度叠层，供连续试运行快照隔离使用。
        """
        with self._lock:
            return EphemeralAdviceProgress(self._entries)

    def __len__(self) -> int:
        with self._lock:
            return len(self._entries)


__all__ = [
    "AdviceCapabilityStatus",
    "AdviceProgress",
    "AdviceProgressKey",
    "AdviceReadMode",
    "AdviceResponseStore",
    "AdviceResult",
    "CachedAdviceSnapshot",
    "EphemeralAdviceProgress",
    "MemoryAdviceResponseStore",
    "PositionAdviceObservation",
]
