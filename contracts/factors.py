"""
单股数值因子、Python 选股方案和逐股审计合同。
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from contracts.common import RunContext, Security
from contracts.configuration import ConfigurationSnapshot, FactorConfiguration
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
from contracts.pools import Candidate, CandidateBatch


class FactorVerdict(StrEnum):
    """
    数据充分但条件不满足为淘汰；输入不足或失败为不可计算。
    """

    PASS = "pass"
    REJECT = "reject"
    UNCOMPUTABLE = "uncomputable"
    NOT_RUN = "not_run"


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
    有限指标与数值含义；行情证据由输入适配器保留。
    """

    value: Decimal
    basis: str


@dataclass(frozen=True)
class FactorUnavailable:
    """
    单股指标不可计算及其原因，不代表正常淘汰。
    """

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
    evaluate: Callable[[FactorInputs, Mapping[str, Decimal]], FactorValue | FactorUnavailable]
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
    plans: tuple[tuple[str, str, str], ...] = ()


class FactorCatalogReader(Protocol):
    """
    核心注入的启动目录读取合同。
    """

    def catalog(self) -> FactorCatalog:
        """
        返回无回调、无秘密的只读目录。
        """
        ...

    def validate(self, factors: tuple[FactorConfiguration, ...]) -> None:
        """
        校验启用因子的存在性与参数；失败抛出中文 ContractViolation。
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
    step: str = ""
    basis: str = ""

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
    单股最终处置、步骤证据，以及截取或后置剔除前的原排名。
    """

    security: Security
    verdict: FactorVerdict
    factors: tuple[FactorResult, ...]
    reason: str = ""
    score: Decimal | None = None
    rank: int | None = None


@dataclass(frozen=True)
class ScreeningResult:
    """
    覆盖原批次全部候选的筛选轮结果，不只返回通过列表。
    """

    context: RunContext
    candidates: tuple[CandidateScreening, ...]
    ordered: tuple[Security, ...] | None = None
    blocked_reason: str = ""


@dataclass(frozen=True)
class SelectionRun:
    """
    方案按自己的步骤使用只读批次与单股测量；不提供行情客户端或下单能力。
    """

    candidates: tuple[Candidate, ...]
    measure: Callable[[Candidate, str, str, tuple[tuple[str, Decimal], ...]], FactorResult]


@dataclass(frozen=True)
class SelectionDecision:
    """
    顺序由方案明确给出；审计须覆盖原批次。阻断时不得给出候选。
    """

    ordered: tuple[Security, ...]
    audit: tuple[CandidateScreening, ...]
    blocked_reason: str = ""


@dataclass(frozen=True)
class SelectionPlan:
    """
    可复用的普通 Python 方案；版本与规则随任务固定，回调仅取得只读输入。
    """

    plan_id: str
    version: str
    name: str
    rules: tuple[str, ...]
    select: Callable[[SelectionRun], SelectionDecision]
    code_digest: str = ""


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
