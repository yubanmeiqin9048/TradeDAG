"""
完整三态筛选结果和通过统一行情准备只读输入的筛选合同。
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from contracts.common import RunContext, Security
from contracts.configuration import ConfigurationSnapshot
from contracts.market import (
    CalendarResult,
    DailyBar,
    DailyField,
    FieldEvidence,
    InputEvidence,
    Market,
    MarketIssue,
    OpeningResult,
)
from contracts.pools import CandidateBatch


class FactorVerdict(StrEnum):
    """
    数据充分但条件不满足为淘汰；输入不足或失败为不可计算。
    """

    PASS = "pass"
    REJECT = "reject"
    UNCOMPUTABLE = "uncomputable"


@dataclass(frozen=True)
class FactorRequirement:
    """
    依据显式参数声明交易日窗口和所需字段；零窗口不请求历史。
    """

    history_count: int
    fields: tuple[DailyField, ...] = ()
    opening: bool = False


@dataclass(frozen=True)
class FactorInputs:
    """
    单股票只读标准输入；历史截至昨日，开盘涨幅为统一行情的百分数。

    可信代码不得联网、修改外部状态或调用终端；同进程执行不承诺安全沙箱。
    """

    security: Security
    trading_date: date
    history: tuple[DailyBar, ...]
    opening_change: Decimal | None = None
    opening: OpeningResult | None = None


@dataclass(frozen=True)
class FactorValue:
    """
    数据充分时的有限指标、比较条件和判断；计算失败由筛选器隔离。
    """

    value: Decimal
    condition: str
    passed: bool
    reason: str


@dataclass(frozen=True)
class FactorDefinition:
    """
    内置和可信本地因子共用定义；参数校验失败抛异常，计算只接收只读输入。
    """

    factor_id: str
    name: str
    validate_parameters: Callable[[Mapping[str, Decimal]], None]
    requirements: Callable[[Mapping[str, Decimal]], FactorRequirement]
    evaluate: Callable[[FactorInputs, Mapping[str, Decimal]], FactorValue]
    parameters: tuple[tuple[str, str, str], ...] = ()
    custom: bool = False


@dataclass(frozen=True)
class FactorCatalogItem:
    """
    只读参数目录，不向管理者暴露计算或校验回调。
    """

    factor_id: str
    name: str
    custom: bool
    parameters: tuple[tuple[str, str, str], ...]


@dataclass(frozen=True)
class FactorCatalog:
    """
    启动加载后的可用定义及局部失败，查询不加载本地代码。
    """

    items: tuple[FactorCatalogItem, ...] = ()
    failures: tuple[tuple[str, str], ...] = ()


class FactorCatalogReader(Protocol):
    """
    核心注入的启动目录读取合同。
    """

    def catalog(self) -> FactorCatalog:
        """
        返回无回调、无秘密的只读目录。
        """
        ...


@dataclass(frozen=True)
class FactorResult:
    """
    一项因子的指标、显式参数、比较说明和完整输入证据。

    history 保存实际原值、冲突和逐字段证据；opening 保存共同开盘版本。
    evidence 保留最小行情合同证据，日线和开盘不可伪造日内源时刻填入该字段。
    """

    factor_id: str
    verdict: FactorVerdict
    value: Decimal | None
    parameters: tuple[tuple[str, Decimal], ...]
    comparison: str
    reason: str
    evidence: tuple[InputEvidence, ...]
    input_dates: tuple[date, ...] = ()
    history: tuple[DailyBar, ...] = ()
    opening: OpeningResult | None = None
    calendar: CalendarResult | None = None
    history_issues: tuple[MarketIssue, ...] = ()

    @property
    def opening_version(self) -> str | None:
        """
        供排序及发送前复核共同开盘版本；缺失时不能视为已确认指标。
        """
        return self.opening.version if self.opening else None

    @property
    def history_evidence(self) -> tuple[FieldEvidence, ...]:
        """
        原样保留逐字段原始证据，不把日线日期伪造成日内源时刻。
        """
        return tuple(evidence for bar in self.history for field in bar.fields for evidence in field.evidence)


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
