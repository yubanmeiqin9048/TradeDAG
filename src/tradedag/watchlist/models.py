from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, with_config
from tradedag_sdk.types import Problem, Security

from tradedag.formula.models import ValueUnit
from tradedag.kernel.tx import WriteTx

type WatchlistLifetime = Literal["permanent", "trading_day"]
type WatchlistWriteOperation = Literal["add", "replace", "remove"]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class WatchlistSnapshotField:
    """
    入池时从上游命名计算节点固定下来的单个显式字段快照。
    """

    name: Annotated[str, Field(description="快照字段名称")]
    value: Annotated[float | None, Field(description="入池时固定的有限数值；缺失或不可计算时为空")] = None
    unit: Annotated[ValueUnit, Field(description="数值展示单位")] = "number"
    computed_at: Annotated[datetime | None, Field(description="该计算字段的固定计算时刻")] = None
    problem: Annotated[Problem | None, Field(description="入池时该字段不可计算的原因；有效时为空")] = None
    source_node_id: Annotated[str | None, Field(description="上游计算节点标识；手工维护时为空")] = None
    source_node_name: Annotated[str | None, Field(description="上游计算节点展示名称")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class WatchlistMember:
    """
    股票池中单个有效成员及其冻结的入池快照；缺报价时仍允许入池并保留不可计算原因。
    """

    security: Annotated[Security, Field(description="按市场与代码确定的沪深普通 A 股或场内 ETF 身份")]
    entered_at: Annotated[datetime, Field(description="本轮入池（或快照刷新）时刻")]
    entry_price: Annotated[Decimal | None, Field(description="入池时采集的最新成交价（元）；缺报价时为空")] = None
    entry_price_problem: Annotated[Problem | None, Field(description="入池价格不可计算的原因；报价有效时为空")] = None
    entry_quote_at: Annotated[datetime | None, Field(description="入池价格对应的行情时点；缺报价时为空")] = None
    source_ids: Annotated[tuple[str, ...], Field(description="入池时携带的选股来源标识列表")] = ()
    entry_rank: Annotated[int | None, Field(description="入池时记录的上游排序名次")] = None
    entry_score: Annotated[float | None, Field(description="入池时记录的上游排序得分")] = None
    snapshot_fields: Annotated[
        tuple[WatchlistSnapshotField, ...],
        Field(description="入池时固定的显式命名计算字段列表"),
    ] = ()
    updated_at: Annotated[datetime | None, Field(description="最近一次写入或刷新快照的时刻")] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class WatchlistSkippedMember:
    """
    添加或移除操作中因归属未知而被跳过的成员及其原因。
    """

    security: Annotated[Security, Field(description="被跳过的证券身份")]
    problem: Annotated[Problem, Field(description="未能确认归属的原因")]


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class Watchlist:
    """
    具名股票池元数据与当前生效成员数摘要；当日有效池按北京时间自然日隔离。
    """

    watchlist_id: Annotated[str, Field(description="股票池稳定标识")]
    name: Annotated[str, Field(description="股票池唯一显示名称")]
    lifetime: Annotated[WatchlistLifetime, Field(description="有效周期：permanent 长期有效，trading_day 当日有效")]
    created_at: Annotated[datetime, Field(description="创建时刻")]
    updated_at: Annotated[datetime, Field(description="最近更新时刻")]
    member_count: Annotated[int, Field(ge=0, description="当前有效成员数")] = 0
    trading_date: Annotated[
        date | None,
        Field(description="当日有效池对应的当前北京时间自然日；长期有效池为空"),
    ] = None


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class WatchlistDetail(Watchlist):
    """
    具名股票池完整视图，包含当前有效成员及其冻结入池快照。
    """

    members: Annotated[tuple[WatchlistMember, ...], Field(description="当前有效成员列表，按市场与代码排序")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class WatchlistDiff:
    """
    一次手工维护或工作流写入股票池产生的结构化成员变更差异，供追溯与股票池事件触发复用。
    """

    watchlist_id: Annotated[str, Field(description="目标股票池稳定标识")]
    watchlist_name: Annotated[str, Field(description="目标股票池名称")]
    lifetime: Annotated[WatchlistLifetime, Field(description="目标股票池有效周期")]
    trading_date: Annotated[date | None, Field(description="写入生效的北京时间自然日；长期池为空")]
    operation: Annotated[WatchlistWriteOperation, Field(description="执行的写入方式：add、replace 或 remove")]
    occurred_at: Annotated[datetime, Field(description="本次写入生效时刻")]
    joined: Annotated[tuple[WatchlistMember, ...], Field(description="本次真实新加入的成员快照")] = ()
    removed: Annotated[tuple[WatchlistMember, ...], Field(description="本次真实移出的原成员快照")] = ()
    updated: Annotated[tuple[WatchlistMember, ...], Field(description="原已在池内且本次刷新了快照的成员")] = ()
    unchanged: Annotated[tuple[WatchlistMember, ...], Field(description="原已在池内且保留旧快照的成员")] = ()
    skipped: Annotated[tuple[WatchlistSkippedMember, ...], Field(description="归属未知而被跳过的成员及原因")] = ()


@with_config(ConfigDict(extra="forbid"))
@dataclass(frozen=True)
class WatchlistMutationResult:
    """
    手工增删股票池成员后的最新池视图与结构化变更差异。
    """

    watchlist: Annotated[WatchlistDetail, Field(description="变更后的股票池完整视图")]
    diff: Annotated[WatchlistDiff, Field(description="本次变更产生的结构化差异")]


@dataclass(frozen=True)
class WatchlistWriteEntry:
    """
    工作流写入股票池时针对单个已确认成员携带的上游元数据与显式计算字段。
    """

    security: Security
    source_ids: tuple[str, ...] = ()
    entry_rank: int | None = None
    entry_score: float | None = None
    snapshot_fields: tuple[WatchlistSnapshotField, ...] = ()


@dataclass(frozen=True)
class WatchlistWriteOrigin:
    """
    记录触发股票池写入的来源工作流、入口、轮次与派生链上下文，供事件驱动防循环与追溯使用。
    """

    workflow_id: str | None = None
    entry_id: str | None = None
    node_id: str | None = None
    run_id: str | None = None
    chain_id: str | None = None
    chain_path: tuple[str, ...] = ()


@dataclass(frozen=True)
class WatchlistMeta:
    """
    纯内存股票池状态机使用的轻量元数据摘要（含稳定标识、名称与有效周期）。
    """

    watchlist_id: str
    name: str
    lifetime: WatchlistLifetime
    created_at: datetime | None = None
    updated_at: datetime | None = None


type WatchlistDiffListener = Callable[[WatchlistDiff], None]
type WatchlistTxDiffListener = Callable[[WriteTx, WatchlistDiff, WatchlistWriteOrigin | None], None]


__all__ = [
    "Watchlist",
    "WatchlistDetail",
    "WatchlistDiff",
    "WatchlistDiffListener",
    "WatchlistLifetime",
    "WatchlistMember",
    "WatchlistMeta",
    "WatchlistMutationResult",
    "WatchlistSkippedMember",
    "WatchlistSnapshotField",
    "WatchlistTxDiffListener",
    "WatchlistWriteEntry",
    "WatchlistWriteOperation",
    "WatchlistWriteOrigin",
]
