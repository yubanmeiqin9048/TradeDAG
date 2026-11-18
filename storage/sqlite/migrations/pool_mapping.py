"""
仅将可证等价的旧股池选股规则转为该池独立使用的表单方案与组合。
"""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

from contracts.configuration import (
    CombinationConfiguration,
    CombinationRevision,
    ConfigurationRevision,
    ConfigurationSnapshot,
)
from contracts.errors import ContractViolation
from factors.registry import FactorRegistry
from pools.config import SOURCE_IDS, validate


def map_legacy_pool(
    snapshot: ConfigurationSnapshot, next_version: int, registry: FactorRegistry
) -> ConfigurationSnapshot:
    """
    保留原池和规则；能证明候选资格与顺序不变才沿用原轮询，否则保留旧字段待确认。
    """
    closed = replace(snapshot, trading_enabled=False)
    previous = snapshot.configuration
    if previous is None or previous.combinations is not None:
        return closed
    combinations: tuple[CombinationConfiguration, ...] = ()
    revisions: tuple[CombinationRevision, ...] = ()
    reason = "旧配置未能验证为等价的组合。"
    if snapshot.source_id != previous.source or previous.source not in SOURCE_IDS:
        reason = "旧外部策略标识无法与当前来源目录匹配。"
    elif previous.sort in ("open_rise_asc", "open_rise_desc") or any(
        factor.enabled and factor.factor_id == "opening_change" for factor in previous.factors
    ):
        reason = "旧开盘规则在行情缺失时的处置与当前方案不同，无法保证候选和顺序等价。"
    elif any(factor.enabled for factor in previous.factors) or previous.selection_plan != "configured":
        reason = "旧筛选条件或方案的去留规则无法验证为等价。"
    if (
        snapshot.source_id == previous.source
        and snapshot.factors == previous.factors
        and previous.selection_plan == "configured"
        and previous.sort == "source"
        and not any(factor.enabled for factor in previous.factors)
    ):
        try:
            validate(previous, registry)
        except ContractViolation:
            pass
        else:
            combinations = (
                CombinationConfiguration(
                    "legacy",
                    previous.source,
                    previous.polling_enabled,
                    previous.polling_start,
                    previous.polling_end,
                    previous.polling_interval_seconds,
                ),
            )
            revisions = (CombinationRevision("legacy", registry.selection_identity(previous), next_version),)
    return replace(
        closed,
        snapshot_id=str(uuid4()),
        version=next_version,
        configuration=replace(
            previous, combinations=combinations, legacy_mapping_reason="" if combinations else reason
        ),
        saved_at=datetime.now(UTC),
        history=(*snapshot.history, ConfigurationRevision(snapshot.version, snapshot.saved_at, previous)),
        selection=None,
        combination_revisions=revisions,
    )
