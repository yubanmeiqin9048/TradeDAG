"""
最小发送准入合同，独立验收不能由行情成功或终端实现类型推定。
"""

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from typing import Protocol

from contracts.common import Exchange, Security
from contracts.market_rules import Board, MarketDecision


class AcceptanceAction(StrEnum):
    """
    查询、提交、撤单与恢复分别准入，不互相替代。
    """

    QUERY = "query"
    SUBMIT = "submit"
    CANCEL = "cancel"
    RECOVER = "recover"


class AcceptanceCapability(StrEnum):
    """
    各实现实际验收的独立能力；同一实现也须分别记录。
    """

    QUOTE = "quote"
    MARKET_RULES = "market_rules"
    QUERY = "query"
    SUBMIT = "submit"
    CANCEL = "cancel"
    RECOVERY = "recovery"


class Verification(StrEnum):
    """
    离线/模拟永不生产放行，现场方式还须与能力匹配。
    """

    OFFLINE = "offline"
    SIMULATED = "simulated"
    ONLINE = "online"
    WINDOWS = "windows"


class EvidenceOrigin(StrEnum):
    """
    独立复核来源与 Adapter 自我声明分开，后者不能开放生产。
    """

    INDEPENDENT = "independent"
    ADAPTER = "adapter"


@dataclass(frozen=True)
class ImplementationIdentity:
    """
    实际装配身份与精确版本，真实/模拟模式显式给定，不依赖具体类型猜测。
    """

    implementation_id: str
    version: str
    simulated: bool = False


@dataclass(frozen=True)
class AcceptanceScope:
    """
    验收适用市场、板块和日期闭区间；推导路径、规则版本、账户必须精确匹配。
    """

    exchange: Exchange
    board: Board
    start: date
    end: date
    date_basis: str
    rule_version: str
    account_id: str


@dataclass(frozen=True)
class AcceptanceRequirement:
    """
    本动作所需实际实现状态；声明支持与当前可用不表示已经独立验收。
    """

    implementation: ImplementationIdentity
    capability: AcceptanceCapability
    scope: AcceptanceScope
    supported: bool
    current_available: bool
    reason: str = ""


@dataclass(frozen=True)
class AcceptanceRecord:
    """
    不可变独立证据，保留 HTTP 既有字段供后续 management 显式转换。

    reviewed_by 标识独立核验者，不接受实际实现自身署名；类型化扩展不能由旧 boolean 推导。
    """

    evidence_id: str
    scope: str
    key: str
    item: str
    result: str
    verification: Verification
    version: str
    reference: str
    notes: str
    verified_at: datetime
    implementation: ImplementationIdentity
    capability: AcceptanceCapability
    applicability: AcceptanceScope
    origin: EvidenceOrigin = EvidenceOrigin.INDEPENDENT
    reviewed_by: str = ""


@dataclass(frozen=True)
class AcceptanceRequest:
    """
    准入只消费本次动作实际所需实现；管理不调用此交易准入入口。
    """

    account_id: str
    security: Security
    trading_date: date
    action: AcceptanceAction
    at: datetime
    requirements: tuple[AcceptanceRequirement, ...]
    rules: MarketDecision | None = None


@dataclass(frozen=True)
class CapabilityDecision:
    """
    支持、当前可用与验收分别输出，缺失记录保留空 evidence_id。
    """

    requirement: AcceptanceRequirement
    supported: bool
    current_available: bool
    accepted: bool
    evidence_id: str | None
    reason: str = ""


@dataclass(frozen=True)
class AcceptanceDecision:
    """
    某账户、证券和日期的适用准入结果；模拟证据不得转换为实机验收。
    """

    account_id: str
    security: Security
    trading_date: date
    allowed: bool
    reason: str = ""
    production_allowed: bool = False
    checks: tuple[CapabilityDecision, ...] = ()
    rules: MarketDecision | None = None
    action: AcceptanceAction | None = None


class Acceptance(Protocol):
    """
    注入独立准入能力，后续实现承接版本、能力及实际适用范围。
    """

    def check(self, account_id: str, security: Security, trading_date: date) -> AcceptanceDecision:
        """
        分别确认所需能力已满足，缺证据时拒绝。
        """
        ...


class IndependentAcceptance(Protocol):
    """
    完整准入入口，不由 Adapter 的生产标志替代独立证据。
    """

    def evaluate(self, request: AcceptanceRequest) -> AcceptanceDecision:
        """
        逐项查询适用记录并判断本次动作，不触发实际验收或外部调用。
        """
        ...
