"""
完整候选批次合同；候选仍需筛选和交易检查。
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol

from contracts.common import Security
from contracts.configuration import ConfigurationSnapshot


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
    """

    security: Security
    source_order: int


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
