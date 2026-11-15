"""
不携带凭据或具体客户端的不可变业务配置快照。
"""

from dataclasses import dataclass
from decimal import Decimal


@dataclass(frozen=True)
class FactorConfiguration:
    """
    显式启停与参数；启用项不允许依赖隐藏的业务默认值。
    """

    factor_id: str
    enabled: bool
    parameters: tuple[tuple[str, Decimal], ...]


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
