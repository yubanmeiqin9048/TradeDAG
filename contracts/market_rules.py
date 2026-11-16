"""
按证券及日期判断市场输入充分性与允许价格范围。
"""

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol

from contracts.common import Security
from contracts.market import MarketSnapshot, QuoteResult


class Board(StrEnum):
    """
    已确认普通股票的规则板块，不能仅据代码推定证券身份有效。
    """

    MAIN = "main"
    CHINEXT = "chinext"
    STAR = "star"
    BEIJING = "beijing"


class TradingAction(StrEnum):
    """
    市场规则仅判断提交和撤单，查询与恢复由各自验收合同判断。
    """

    BUY = "buy"
    SELL = "sell"
    CANCEL = "cancel"


class RuleAuthority(StrEnum):
    """
    规则依据出处；SDK 本地计算不能作为交易所原生或独立核验依据。
    """

    EXCHANGE = "exchange"
    INDEPENDENT = "independent"
    SDK_HELPER = "sdk_helper"


class EventStatus(StrEnum):
    """
    IPO 或权息状态；明确无事件与未取得依据严格区分。
    """

    UNKNOWN = "unknown"
    NONE = "none"
    EVENT = "event"


@dataclass(frozen=True)
class RuleEvidence:
    """
    同证券同日的规则或事件证据；reference 是可独立复核的引用。
    """

    security: Security
    trading_date: date
    source_id: str
    version: str
    reference: str
    authority: RuleAuthority


@dataclass(frozen=True)
class RuleInputs:
    """
    显式取得的当日价格边界和事件依据，金额为元；缺输入不默认无事件。

    IPO/权息存在事件时仍须给出该日适用的原生或独立边界，不能自行按比例猜测。
    """

    security: Security
    trading_date: date
    lower_limit: Decimal | None
    upper_limit: Decimal | None
    boundary_evidence: RuleEvidence | None = None
    ipo: EventStatus = EventStatus.UNKNOWN
    ipo_evidence: RuleEvidence | None = None
    corporate_action: EventStatus = EventStatus.UNKNOWN
    corporate_action_evidence: RuleEvidence | None = None
    tick: Decimal = Decimal("0.01")


@dataclass(frozen=True)
class TradingPhase:
    """
    可发送与可撤单独立于定价依据；间隙和午休允许发送不表示可以定价。
    """

    name: str
    can_send: bool
    can_cancel: bool
    pricing: str | None


@dataclass(frozen=True)
class RuleDependency:
    """
    规则实际消费的行情实现、SDK 版本和逐股日期推导路径，供验收精确匹配。
    """

    source_id: str
    implementation_version: str
    date_basis: str


@dataclass(frozen=True)
class RuleRequest:
    """
    消费统一行情和同日规则输入；数量单位为股，price 为拟申报元限价。

    account_quantity 仅用于卖出全部零股余额例外，不代表 T+1 或可卖量已检查。
    """

    security: Security
    trading_date: date
    action: TradingAction
    at: datetime
    monotonic: float
    quote: QuoteResult | None = None
    inputs: RuleInputs | None = None
    quantity: int | None = None
    price: Decimal | None = None
    account_quantity: int | None = None


@dataclass(frozen=True)
class MarketDecision:
    """
    交易阶段、输入与规则充分性独立于行情请求成功；边界含等号，金额为元。
    """

    security: Security
    trading_date: date
    allowed: bool
    minimum_price: Decimal
    maximum_price: Decimal
    reason: str = ""
    data_valid: bool = False
    inputs_sufficient: bool = False
    applicable: bool = False
    phase: TradingPhase | None = None
    board: Board | None = None
    rule_version: str = ""
    minimum_quantity: int = 0
    quantity_step: int = 0
    maximum_quantity: int = 0
    reasons: tuple[str, ...] = ()
    action: TradingAction | None = None
    evaluated_at: datetime | None = None
    implementation_id: str = ""
    dependencies: tuple[RuleDependency, ...] = ()


class MarketRules(Protocol):
    """
    独立评估指定证券日期的交易准入，缺少依据时阻止发送。
    """

    def evaluate(self, market: MarketSnapshot) -> MarketDecision:
        """
        返回适用规则与价格范围，不自行取得行情或发送委托。
        """
        ...


class TradeRules(Protocol):
    """
    完整规则消费者入口；核心只关联身份并强制检查结果，不复制规则算法。
    """

    def evaluate_trade(self, request: RuleRequest) -> MarketDecision:
        """
        分别返回行情有效性、输入充分性、规则适用性及动作约束。
        """
        ...


class RuleInputProvider(Protocol):
    """
    注入当日原生或独立规则证据；失败返回缺口或抛异常，绝不默认无 IPO/权息。
    """

    def get(self, security: Security, trading_date: date) -> RuleInputs:
        """
        返回同证券同日不可变规则输入，不发送委托。
        """
        ...
