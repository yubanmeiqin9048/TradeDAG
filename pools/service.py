"""
股池校验、候选取得与同日冲突决策；事务和日期准入由核心统一编排。
"""

from dataclasses import replace
from datetime import date

from contracts.configuration import (
    ConfigurationSnapshot,
    FactorConfigurationValidator,
    PoolConfiguration,
    SelectionIdentity,
)
from contracts.pools import BatchStatus, CandidateBatch, CandidateSource, PoolDay
from pools.config import validate


class PoolService:
    """
    注入来源与因子校验合同，不保存凭据、不自行提交数据库。
    """

    def __init__(self, source: CandidateSource, factors: FactorConfigurationValidator) -> None:
        self._source = source
        self._factors = factors

    def validate(self, configuration: PoolConfiguration) -> None:
        """
        非法配置抛出 ContractViolation；不改变有效版本。
        """
        validate(configuration, self._factors)
        self.selection_identity(configuration)

    def selection_identity(self, configuration: PoolConfiguration | None) -> SelectionIdentity:
        """
        固定已注册方案版本及规则，不运行 Python 方案。
        """
        return self._factors.selection_identity(configuration)

    def acquire(self, snapshot: ConfigurationSnapshot, trading_date: date) -> CandidateBatch:
        """
        通过注入的来源取得本日完整结果，暂不发布。
        """
        return self._source.acquire(snapshot, trading_date)

    def resolve(self, previous: PoolDay | None, received: CandidateBatch) -> PoolDay:
        """
        同日相同身份和顺序复用原批次及获取时刻；变化报冲突，失败与待发布单独保留。
        """
        batch = previous.batch if previous is not None else None
        latest = received
        if batch is not None and received.status == BatchStatus.VALID:
            if batch.source_id == received.source_id and batch.candidates == received.candidates:
                latest = batch
            else:
                latest = replace(
                    received, status=BatchStatus.CONFLICT, reason="同日来源、候选身份或顺序变化，保留原完整批次。"
                )
        elif received.status == BatchStatus.VALID:
            batch = received
        return PoolDay(received.pool_id, received.trading_date, batch, latest)
