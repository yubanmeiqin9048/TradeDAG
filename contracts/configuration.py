"""
不携带凭据或具体客户端的不可变业务配置快照。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Protocol


@dataclass(frozen=True)
class FactorConfiguration:
    """
    显式启停与参数；启用项不允许依赖隐藏的业务默认值。
    """

    factor_id: str
    enabled: bool
    parameters: tuple[tuple[str, Decimal], ...]


class FactorConfigurationValidator(Protocol):
    """
    注入因子定义的存在性及参数校验；失败抛出中文 ContractViolation，禁用项允许无参数。
    """

    def validate(self, factors: tuple[FactorConfiguration, ...]) -> None:
        """
        校验全部引用定义和启用项参数，不执行因子计算。
        """
        ...

    def selection_identity(self, configuration: PoolConfiguration | None) -> SelectionIdentity:
        """
        取得注册方案的版本与实际规则，不执行选股。
        """
        ...


@dataclass(frozen=True)
class BuyingConfiguration:
    """
    股池预算与费用估算依据；金额为元，滑点为百分数，费率为小数比例。
    """

    budget_yuan: Decimal
    allocation: str
    slots: int | None
    commission_rate: Decimal
    minimum_commission_yuan: Decimal
    transfer_rate: Decimal
    fee_basis: str
    buy_slippage_pct: Decimal = Decimal(0)


@dataclass(frozen=True)
class TimedSell:
    """
    买入成交日为第零日，达到交易日数后在北京时刻提交卖出。
    """

    trading_days: int
    submit_time: str


@dataclass(frozen=True)
class SellingConfiguration:
    """
    独立可选卖出条件；比例使用百分数，空值表示不启用该条件。
    """

    take_profit_pct: Decimal | None = None
    stop_loss_pct: Decimal | None = None
    max_holding_days: int | None = None
    timed: TimedSell | None = None
    sell_slippage_pct: Decimal = Decimal(0)
    auction_discount_pct: Decimal | None = None


@dataclass(frozen=True)
class CombinationConfiguration:
    """
    池内稳定标识、外部策略和选股方案；窗口为北京时间 [开始,结束)，间隔为秒。
    """

    combination_id: str
    source: str
    polling_enabled: bool
    polling_start: str
    polling_end: str
    polling_interval_seconds: int
    selection_plan: str = "configured"


@dataclass(frozen=True)
class PoolConfiguration:
    """
    管理字段对应的完整业务配置；轮询时间为北京 HH:MM，候选始终保留来源顺序。
    """

    name: str
    source: str
    processing_order: int
    polling_enabled: bool
    polling_start: str
    polling_end: str
    polling_interval_seconds: int
    sort: str
    factors: tuple[FactorConfiguration, ...] = ()
    buying: BuyingConfiguration | None = None
    selling: SellingConfiguration | None = None
    selection_plan: str = "configured"
    combinations: tuple[CombinationConfiguration, ...] | None = None
    legacy_mapping_reason: str = ""


@dataclass(frozen=True)
class SelectionIdentity:
    """
    接纳时固定的选股方案版本及其可读规则；本地代码另固定文件内容摘要。
    """

    plan_id: str
    version: str
    rules: tuple[str, ...]
    code_digest: str = ""


@dataclass(frozen=True)
class CombinationRevision:
    """
    当前组合的固定方案依据和轮询代次；轮询代次与发送授权代次相互独立。
    """

    combination_id: str
    selection: SelectionIdentity
    polling_generation: int


@dataclass(frozen=True)
class ConfigurationRevision:
    """
    已激活配置的历史业务依据；保存时间为原始时间，不在查询时刷新。
    """

    version: int
    saved_at: datetime | None
    configuration: PoolConfiguration | None


@dataclass(frozen=True)
class ConfigurationSnapshot:
    """
    任务接收时固定的业务依据；金额以元计，版本与授权代次供发送前复核。
    """

    snapshot_id: str
    version: int
    pool_id: str
    source_id: str
    budget: Decimal
    factors: tuple[FactorConfiguration, ...]
    authorization_generation: int
    trading_enabled: bool
    configuration: PoolConfiguration | None = None
    saved_at: datetime | None = None
    history: tuple[ConfigurationRevision, ...] = ()
    selection: SelectionIdentity | None = None
    combination_id: str | None = None
    polling_generation: int = 0
    combination_revisions: tuple[CombinationRevision, ...] = ()

    def for_combination(self, combination_id: str) -> ConfigurationSnapshot | None:
        """
        固定该组合的规则与共享池参数；停用组合仍可投影供历史查看。
        """
        if self.configuration is None:
            return None
        config = next(
            (item for item in self.configuration.combinations or () if item.combination_id == combination_id), None
        )
        revision = next((item for item in self.combination_revisions if item.combination_id == combination_id), None)
        if config is None or revision is None:
            return None
        effective = configuration_for_combination(self.configuration, config)
        return replace(
            self,
            source_id=effective.source,
            factors=effective.factors,
            configuration=effective,
            history=(),
            selection=revision.selection,
            combination_id=combination_id,
            polling_generation=revision.polling_generation,
            combination_revisions=(),
            authorization_generation=0,
            trading_enabled=False,
        )


def configuration_for_combination(pool: PoolConfiguration, combination: CombinationConfiguration) -> PoolConfiguration:
    """
    定制 Python 方案自带规则；表单方案复用股池中的筛选和排序，买卖参数始终按股池共享。
    """
    return replace(
        pool,
        source=combination.source,
        polling_enabled=combination.polling_enabled,
        polling_start=combination.polling_start,
        polling_end=combination.polling_end,
        polling_interval_seconds=combination.polling_interval_seconds,
        selection_plan=combination.selection_plan,
        sort=pool.sort if combination.selection_plan == "configured" else "source",
        factors=pool.factors if combination.selection_plan == "configured" else (),
        combinations=None,
    )
