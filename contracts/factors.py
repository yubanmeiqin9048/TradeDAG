"""
完整三态筛选结果和通过统一行情准备只读输入的筛选合同。
"""

from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from contracts.common import RunContext, Security
from contracts.configuration import ConfigurationSnapshot
from contracts.market import InputEvidence, Market
from contracts.pools import CandidateBatch


class FactorVerdict(StrEnum):
    """
    数据充分但条件不满足为淘汰；输入不足或失败为不可计算。
    """

    PASS = "pass"
    REJECT = "reject"
    UNCOMPUTABLE = "uncomputable"


@dataclass(frozen=True)
class FactorResult:
    """
    一项因子的指标、显式参数、比较说明和输入证据。
    """

    factor_id: str
    verdict: FactorVerdict
    value: Decimal | None
    parameters: tuple[tuple[str, Decimal], ...]
    comparison: str
    reason: str
    evidence: tuple[InputEvidence, ...]


@dataclass(frozen=True)
class CandidateScreening:
    """
    一只候选的全部启用项结果，顺序沿用配置，不短路。
    """

    security: Security
    verdict: FactorVerdict
    factors: tuple[FactorResult, ...]


@dataclass(frozen=True)
class ScreeningResult:
    """
    覆盖原批次全部候选的筛选轮结果，不只返回通过列表。
    """

    context: RunContext
    candidates: tuple[CandidateScreening, ...]


class Screening(Protocol):
    """
    实现负责需求准备、单项失败隔离与三态组合；核心核验关联与完整性。
    """

    def screen(
        self, context: RunContext, batch: CandidateBatch, snapshot: ConfigurationSnapshot, market: Market
    ) -> ScreeningResult:
        """
        只使用注入行情，返回全部候选的只读解释。
        """
        ...
