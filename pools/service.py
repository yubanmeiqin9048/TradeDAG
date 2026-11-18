"""
股池校验、候选取得与同日冲突决策；事务和日期准入由核心统一编排。
"""

import re
from dataclasses import replace
from datetime import date

from contracts.configuration import (
    ConfigurationSnapshot,
    FactorConfigurationValidator,
    PoolConfiguration,
    SelectionIdentity,
    configuration_for_combination,
)
from contracts.errors import ContractViolation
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
        if configuration.combinations is None:
            self.selection_identity(configuration)
            return
        identifiers: set[str] = set()
        pairs: set[tuple[str, str]] = set()
        for index, item in enumerate(configuration.combinations):
            prefix = f"combinations.{index}"
            pair = (item.source, item.selection_plan)
            if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", item.combination_id) or item.combination_id in identifiers:
                raise ContractViolation("组合标识无效或重复。", fields=(f"{prefix}.combination_id",))
            if pair in pairs:
                raise ContractViolation("同一外部策略和选股方案已经组合。", fields=(prefix,))
            identifiers.add(item.combination_id)
            pairs.add(pair)
            effective = configuration_for_combination(configuration, item)
            try:
                validate(effective, self._factors)
                self.selection_identity(effective)
            except ContractViolation as exc:
                raise ContractViolation(str(exc), fields=tuple(f"{prefix}.{field}" for field in exc.fields)) from exc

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
