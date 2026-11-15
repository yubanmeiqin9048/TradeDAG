"""
普通股票身份、阶段和数量约束；不读取 SDK 或发起外部请求。
"""

from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from math import isfinite

from contracts.common import Exchange, Security
from contracts.market import QuoteEvidence, QuoteField
from contracts.market_rules import (
    Board,
    EventStatus,
    RuleAuthority,
    RuleEvidence,
    RuleRequest,
    TradingAction,
    TradingPhase,
)

BEIJING = timezone(timedelta(hours=8))
QUANTITIES = {
    Board.MAIN: (100, 100, 1000000),
    Board.CHINEXT: (100, 100, 300000),
    Board.STAR: (200, 1, 100000),
    Board.BEIJING: (100, 1, 1000000),
}


def stock_board(security: Security) -> Board | None:
    """
    同时核对已确认身份、六位 ASCII 代码与交易所，未知普通股票保持不适用。
    """
    code = security.code
    if not security.confirmed or len(code) != 6 or not code.isascii() or not code.isdigit():
        return None
    if security.exchange == Exchange.SH:
        if code.startswith("688"):
            return Board.STAR
        if code.startswith(("600", "601", "603", "605")):
            return Board.MAIN
    if security.exchange == Exchange.SZ:
        if code.startswith(("300", "301")):
            return Board.CHINEXT
        if code.startswith(("000", "001", "002", "003")):
            return Board.MAIN
    if security.exchange == Exchange.BJ and code.startswith(("4", "8", "920")):
        return Board.BEIJING
    return None


def resolve_phase(at: datetime) -> TradingPhase:
    """
    按北京时间迁入既有左闭右开阶段，15:00 起关闭；不推断是否交易日。
    """
    current = at.astimezone(BEIJING).time()
    if time(9, 15) <= current < time(9, 25):
        return TradingPhase("opening_auction", True, current < time(9, 20), "auction")
    if time(9, 25) <= current < time(9, 30):
        return TradingPhase("opening_gap", True, True, None)
    if time(9, 30) <= current < time(11, 30):
        return TradingPhase("morning", True, True, "continuous")
    if time(11, 30) <= current < time(13):
        return TradingPhase("lunch", True, True, None)
    if time(13) <= current < time(14, 57):
        return TradingPhase("afternoon", True, True, "continuous")
    if time(14, 57) <= current < time(15):
        return TradingPhase("closing_auction", True, False, "auction")
    return TradingPhase("closed", False, False, None)


def valid_price(value: Decimal | None) -> bool:
    """
    普通股票价格必须为正、有限且落在一分档位，先拒绝非有限值避免十进制运算异常。
    """
    return value is not None and value.is_finite() and value > 0 and value % Decimal("0.01") == 0


def evidence_valid(evidence: RuleEvidence | None, request: RuleRequest) -> bool:
    """
    规则依据必须绑定本证券本日，SDK helper 即使声明正常也不具有独立权威。
    """
    return (
        evidence is not None
        and evidence.security == request.security
        and evidence.trading_date == request.trading_date
        and evidence.authority in (RuleAuthority.EXCHANGE, RuleAuthority.INDEPENDENT)
        and all(value.strip() for value in (evidence.source_id, evidence.version, evidence.reference))
    )


def inputs_sufficient(request: RuleRequest) -> bool:
    """
    同日边界、IPO 和权息均须有显式依据，不能用缺失事件代替无事件。
    """
    inputs = request.inputs
    return (
        inputs is not None
        and inputs.security == request.security
        and inputs.trading_date == request.trading_date
        and inputs.ipo in (EventStatus.NONE, EventStatus.EVENT)
        and inputs.corporate_action in (EventStatus.NONE, EventStatus.EVENT)
        and all(
            evidence_valid(item, request)
            for item in (inputs.boundary_evidence, inputs.ipo_evidence, inputs.corporate_action_evidence)
        )
        and inputs.tick == Decimal("0.01")
        and valid_price(inputs.lower_limit)
        and valid_price(inputs.upper_limit)
        and inputs.lower_limit is not None
        and inputs.upper_limit is not None
        and inputs.lower_limit <= inputs.upper_limit
    )


def fresh(evidence: tuple[QuoteEvidence, ...], request: RuleRequest, phase: TradingPhase) -> bool:
    """
    消费前再次检查三路年龄闭区间 [0,5] 与同一阶段，不因曾可用而放行过期证据。
    """
    if not evidence or not isfinite(request.monotonic) or request.at.utcoffset() is None:
        return False
    return all(
        item.trading_date == request.trading_date
        and item.source_time is not None
        and item.source_time.utcoffset() is not None
        and item.fetched_at.utcoffset() is not None
        and bool(item.date_basis.strip())
        and bool(item.version.strip())
        and bool(item.sdk_version.strip())
        and bool(item.source_id.strip())
        and item.phase == phase.name
        and resolve_phase(item.source_time).name == phase.name
        and 0 <= (request.at - item.source_time).total_seconds() <= 5
        and 0 <= (request.at - item.fetched_at).total_seconds() <= 5
        and 0 <= request.monotonic - item.fetched_monotonic <= 5
        for item in evidence
    )


def quote_valid(request: RuleRequest, phase: TradingPhase | None) -> bool:
    """
    只消费动作所需字段，不将响应总体可用性或历史数据当作实时证据。
    """
    quote = request.quote
    if (
        quote is None
        or phase is None
        or quote.request.security != request.security
        or quote.request.trading_date != request.trading_date
    ):
        return False
    status = quote.get(QuoteField.TRADING)
    if not status.usable or status.value is not True or not fresh(status.evidence, request, phase):
        return False
    last = quote.get(QuoteField.LAST)
    if (
        not last.usable
        or not isinstance(last.value, Decimal)
        or not valid_price(last.value)
        or not fresh(last.evidence, request, phase)
    ):
        return False
    if phase.pricing == "auction" and request.action == TradingAction.SELL:
        reference = quote.get(QuoteField.PRECLOSE)
        return (
            reference.usable
            and isinstance(reference.value, Decimal)
            and valid_price(reference.value)
            and fresh(reference.evidence, request, phase)
        )
    book = quote.book
    if book is None or not book.usable or not fresh(book.evidence, request, phase):
        return False
    levels = book.asks if request.action == TradingAction.BUY else book.bids
    return any(
        item.rank == 1 and not item.no_order and valid_price(item.price) and item.quantity > 0 for item in levels
    )


def price_in_bounds(request: RuleRequest) -> bool:
    """
    拟申报价、最新价与所需一档均在含端点的边界内；集合竞价昨收不套当日边界。
    """
    inputs, quote = request.inputs, request.quote
    if inputs is None or inputs.lower_limit is None or inputs.upper_limit is None or quote is None:
        return False
    prices = [request.price, quote.get(QuoteField.LAST).value]
    phase = resolve_phase(request.at)
    if phase.pricing == "continuous" and quote.book is not None:
        levels = quote.book.asks if request.action == TradingAction.BUY else quote.book.bids
        prices.extend(item.price for item in levels if item.rank == 1)
    return all(
        isinstance(value, Decimal) and valid_price(value) and inputs.lower_limit <= value <= inputs.upper_limit
        for value in prices
    )


def quantity_valid(request: RuleRequest, board: Board) -> bool:
    """
    单笔上下限含等号，不拆单；卖出仅账户全部零股余额可例外最小量与步长。
    """
    quantity = request.quantity
    minimum, step, maximum = QUANTITIES[board]
    if type(quantity) is not int or not 0 < quantity <= maximum:
        return False
    if quantity >= minimum and quantity % step == 0:
        return True
    return (
        request.action == TradingAction.SELL
        and type(request.account_quantity) is int
        and quantity == request.account_quantity
    )
