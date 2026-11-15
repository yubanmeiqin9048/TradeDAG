"""
市场规则消费者入口，与统一行情共享同一个 PhaseResolver 实现。
"""

from datetime import datetime
from decimal import Decimal

from contracts.common import Security
from contracts.market import MarketSnapshot, QuoteField
from contracts.market_rules import MarketDecision, RuleDependency, RuleRequest, TradingAction, TradingPhase
from market_rules.config import RulesConfig
from market_rules.rules import (
    BEIJING,
    QUANTITIES,
    inputs_sufficient,
    price_in_bounds,
    quantity_valid,
    quote_valid,
    resolve_phase,
    stock_board,
)


class MarketRulesService:
    """
    显式构造只保存配置，不取得行情、不启动工作或宣称生产验收。
    """

    def __init__(self, config: RulesConfig | None = None) -> None:
        self._config = config if config is not None else RulesConfig()

    def resolve_phase(self, security: Security, at: datetime) -> TradingPhase | None:
        """
        身份、时区或规则日期不适用时返回空，不猜测阶段。
        """
        if (
            stock_board(security) is None
            or at.utcoffset() is None
            or not self._config.valid_from <= at.astimezone(BEIJING).date() <= self._config.valid_until
        ):
            return None
        return resolve_phase(at)

    def phase(self, security: Security, at: datetime) -> str | None:
        """
        提供统一行情所消费的同一阶段名称，保留开盘、上午与下午的区别。
        """
        result = self.resolve_phase(security, at)
        return result.name if result else None

    def evaluate(self, market: MarketSnapshot) -> MarketDecision:
        """
        最小旧核心视图缺少规则输入与动作，明确阻断，后续装配须使用完整合同。
        """
        return MarketDecision(
            market.security, market.trading_date, False, Decimal(0), Decimal(0), "请提供动作及同日 RuleInputs。"
        )

    def evaluate_trade(self, request: RuleRequest) -> MarketDecision:
        """
        分别评估行情、输入和适用性，保留全部阻断原因，不执行定价、预算或发送。
        """
        board = stock_board(request.security)
        phase = self.resolve_phase(request.security, request.at)
        applicable = (
            board is not None
            and phase is not None
            and request.action in TradingAction
            and request.at.astimezone(BEIJING).date() == request.trading_date
        )
        cancel = request.action == TradingAction.CANCEL
        data = quote_valid(request, phase) if not cancel else False
        sufficient = inputs_sufficient(request) if not cancel else False
        reasons: list[str] = []
        if not applicable:
            reasons.append("证券身份、市场、规则日期或当前日期不适用。")
        if cancel:
            if phase is None or not phase.can_cancel:
                reasons.append("当前阶段不能撤单。")
        else:
            if not data:
                reasons.append("所需实时行情、身份、状态、年龄或阶段无效。")
            if not sufficient:
                reasons.append("价格边界、IPO 或权息规则依据不足，SDK helper 不能替代。")
            if phase is None or phase.pricing is None:
                reasons.append("当前阶段没有定价依据。")
            elif request.action == TradingAction.BUY and phase.pricing != "continuous":
                reasons.append("集合竞价买入尚无已决定价规则。")
            if board is None or not quantity_valid(request, board):
                reasons.append("申报数量不满足最小量、步长、全部零股余额例外或单笔上限。")
            if sufficient and not price_in_bounds(request):
                reasons.append("申报价、最新价或所需一档不符合价格档位及含端点边界。")
        minimum, step, maximum = QUANTITIES[board] if board else (0, 0, 0)
        inputs = request.inputs
        evidence = ()
        if not cancel and request.quote is not None:
            quote = request.quote
            evidence = quote.get(QuoteField.LAST).evidence + quote.get(QuoteField.TRADING).evidence
            if phase is not None and phase.pricing == "auction":
                evidence += quote.get(QuoteField.PRECLOSE).evidence
            elif quote.book is not None:
                evidence += quote.book.evidence
        dependencies = tuple(
            dict.fromkeys(RuleDependency(item.source_id, item.sdk_version, item.date_basis) for item in evidence)
        )
        return MarketDecision(
            request.security,
            request.trading_date,
            not reasons,
            inputs.lower_limit if sufficient and inputs and inputs.lower_limit is not None else Decimal(0),
            inputs.upper_limit if sufficient and inputs and inputs.upper_limit is not None else Decimal(0),
            "；".join(reasons),
            data,
            sufficient,
            applicable,
            phase,
            board,
            self._config.version,
            minimum,
            step,
            maximum,
            tuple(reasons),
            request.action,
            request.at,
            self._config.implementation_id,
            dependencies,
        )
