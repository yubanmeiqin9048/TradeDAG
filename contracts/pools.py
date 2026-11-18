"""
完整候选批次合同；候选仍需筛选和交易检查。
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from contracts.common import Security
from contracts.configuration import ConfigurationSnapshot, PoolConfiguration, SelectionIdentity


class BatchStatus(StrEnum):
    """
    有效空批次与尚未发布、失败、同日冲突分别表达。
    """

    VALID = "valid"
    PENDING = "pending"
    FAILED = "failed"
    CONFLICT = "conflict"


@dataclass(frozen=True)
class Candidate:
    """
    证券与原始来源顺序；不携带可直接发送的指令。

    source_opening_change 为外部选股来源附带的开盘涨幅百分数（2.5 表示 2.5%）；
    None 表示未取得该值。仅用于展示或核验，不替代统一行情确认的开盘涨幅。
    """

    security: Security
    source_order: int
    name: str = ""
    source_opening_change: Decimal | None = None


@dataclass(frozen=True)
class CandidateBatch:
    """
    同一股池同日的完整有序候选和有效性原因。
    """

    batch_id: str
    pool_id: str
    source_id: str
    trading_date: date
    fetched_at: datetime
    candidates: tuple[Candidate, ...]
    status: BatchStatus
    reason: str = ""


class CandidateSource(Protocol):
    """
    返回完整批次；实现负责同日复用与冲突，不以空列表冒充失败。
    """

    def acquire(self, snapshot: ConfigurationSnapshot, trading_date: date) -> CandidateBatch:
        """
        按快照来源取得指定交易日的候选。
        """
        ...


@dataclass(frozen=True)
class PoolDay:
    """
    每个股池、交易日和外部策略分别保存唯一完整批次与最近尝试；失败或冲突不覆盖原批次。
    source_id 为 None 表示使用旧记录的无策略键，供保留历史证据。
    """

    pool_id: str
    trading_date: date
    batch: CandidateBatch | None
    latest: CandidateBatch
    source_id: str | None = None


@dataclass(frozen=True)
class PoolView:
    """
    当前配置和指定自然日的批次状态；无记录不回退到其他日期。
    """

    configuration: ConfigurationSnapshot
    day: PoolDay | None


class Pools(CandidateSource, Protocol):
    """
    核心注入的股池业务能力；校验与冲突决策不自行提交存储。
    """

    def validate(self, configuration: PoolConfiguration) -> None:
        """
        非法配置抛出 ContractViolation，不激活或修改已有快照。
        """
        ...

    def selection_identity(self, configuration: PoolConfiguration | None) -> SelectionIdentity:
        """
        固定方案版本与规则。
        """
        ...

    def resolve(self, previous: PoolDay | None, received: CandidateBatch) -> PoolDay:
        """
        复用相同完整批次或保留原批次并报告冲突。
        """
        ...
