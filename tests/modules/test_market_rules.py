"""
经统一行情消费者边界验证规则阶段，离线夹具不代表市场实机验收。
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest

from contracts.common import Deadline, Exchange, Security
from contracts.market import QuoteEvidence, QuoteField, QuoteRequest, QuoteValue, ResultStatus
from contracts.market_rules import EventStatus, RuleAuthority, RuleEvidence, RuleInputs, RuleRequest, TradingAction
from market.adapters.baostock import BaoStockAdapter
from market.adapters.base import SourceMoment
from market.adapters.eltdx import EltdxAdapter
from market.service import MarketService
from market_rules.service import MarketRulesService
from tests.modules.market.test_history import BaoSDK, Clock
from tests.modules.market.test_realtime import SECURITY, TODAY, FixtureMoments, Quotes


@pytest.mark.parametrize(
    "moment,name,pricing,cancel",
    [
        ("09:14:59.999999", "closed", None, False),
        ("09:15:00", "opening_auction", "auction", True),
        ("09:19:59.999999", "opening_auction", "auction", True),
        ("09:20:00", "opening_auction", "auction", False),
        ("09:25:00", "opening_gap", None, True),
        ("09:30:00", "morning", "continuous", True),
        ("11:29:59.999999", "morning", "continuous", True),
        ("11:30:00", "lunch", None, True),
        ("13:00:00", "afternoon", "continuous", True),
        ("14:57:00", "closing_auction", "auction", False),
        ("15:00:00", "closed", None, False),
    ],
)
def test_phase_boundaries_keep_existing_send_cancel_and_pricing_semantics(
    moment: str, name: str, pricing: str | None, cancel: bool
) -> None:
    rules = MarketRulesService()
    at = datetime.fromisoformat(f"2026-11-16T{moment}+08:00")
    phase = rules.resolve_phase(SECURITY, at)
    assert phase is not None
    assert (phase.name, phase.pricing, phase.can_cancel) == (name, pricing, cancel)
    assert phase.can_send is (name != "closed")
    assert rules.phase(SECURITY, at.astimezone(UTC)) == name


def trade_fixture() -> tuple[MarketRulesService, RuleRequest]:
    clock = Clock()
    rules = MarketRulesService()

    class Moments(FixtureMoments):
        def __call__(self, endpoint: str, security: Security, raw: Any) -> SourceMoment:
            return replace(super().__call__(endpoint, security, raw), phase=rules.phase(security, self.at))

    class TradingQuotes(Quotes):
        def legacy(self, codes: list[str]) -> list[SimpleNamespace]:
            return [SimpleNamespace(exchange="sz", code="000001", market_id=0, trading_status_raw=0)]

    market = MarketService(
        EltdxAdapter(TradingQuotes(), clock, Moments(clock)), BaoStockAdapter(BaoSDK(), clock), clock, rules
    )
    quote = market.quote(QuoteRequest(SECURITY, TODAY, (QuoteField.LAST, QuoteField.TRADING), 1), Deadline(110))
    assert quote.status == ResultStatus.AVAILABLE
    evidence = RuleEvidence(SECURITY, TODAY, "独立规则夹具", "rules-1", "fixture://rules", RuleAuthority.INDEPENDENT)
    inputs = RuleInputs(
        SECURITY,
        TODAY,
        Decimal(9),
        Decimal(11),
        evidence,
        EventStatus.NONE,
        evidence,
        EventStatus.NONE,
        evidence,
    )
    return rules, RuleRequest(
        SECURITY, TODAY, TradingAction.BUY, clock.now(), clock.monotonic(), quote, inputs, 100, Decimal("10.50")
    )


def test_unified_quote_consumption_exposes_independent_data_rules_and_price_dimensions() -> None:
    rules, request = trade_fixture()
    result = rules.evaluate_trade(request)
    assert result.allowed
    assert result.data_valid and result.inputs_sufficient and result.applicable
    assert (result.minimum_price, result.maximum_price) == (Decimal(9), Decimal(11))
    assert (result.minimum_quantity, result.quantity_step, result.maximum_quantity) == (100, 100, 1000000)


@pytest.mark.parametrize("missing", ["ipo", "corporate_action", "ipo_evidence", "corporate_action_evidence", "helper"])
def test_missing_ipo_or_corporate_action_and_sdk_helper_never_default_to_no_event(missing: str) -> None:
    rules, request = trade_fixture()
    assert request.inputs is not None and request.inputs.boundary_evidence is not None
    if missing in ("ipo", "corporate_action"):
        inputs = replace(request.inputs, **{missing: EventStatus.UNKNOWN})
    elif missing == "helper":
        inputs = replace(
            request.inputs,
            boundary_evidence=replace(request.inputs.boundary_evidence, authority=RuleAuthority.SDK_HELPER),
        )
    else:
        inputs = replace(request.inputs, **{missing: None})
    result = rules.evaluate_trade(replace(request, inputs=inputs))
    assert not result.allowed and not result.inputs_sufficient
    assert result.data_valid and result.applicable


@pytest.mark.parametrize(
    "price,allowed",
    [
        ("9.00", True),
        ("11.00", True),
        ("8.99", False),
        ("11.01", False),
        ("10.501", False),
        ("NaN", False),
        ("Infinity", False),
    ],
)
def test_price_bounds_include_endpoints_and_require_finite_cent_ticks(price: str, allowed: bool) -> None:
    rules, request = trade_fixture()
    result = rules.evaluate_trade(replace(request, price=Decimal(price)))
    assert result.allowed is allowed
    assert result.data_valid and result.inputs_sufficient and result.applicable


@pytest.mark.parametrize("seconds,allowed", [(0, True), (5, True), (5.000001, False), (-0.000001, False)])
def test_consumer_rechecks_closed_interval_quote_age_before_rule_admission(seconds: float, allowed: bool) -> None:
    from datetime import timedelta

    rules, request = trade_fixture()
    result = rules.evaluate_trade(
        replace(request, at=request.at + timedelta(seconds=seconds), monotonic=request.monotonic + seconds)
    )
    assert result.allowed is allowed
    assert result.data_valid is allowed
    assert result.inputs_sufficient


def test_rule_inputs_and_quote_cannot_be_reused_for_another_identity_or_date() -> None:
    from contracts.common import Exchange

    rules, request = trade_fixture()
    other = Security(Exchange.SH, "600000", True)
    result = rules.evaluate_trade(replace(request, security=other))
    assert not result.allowed and not result.data_valid and not result.inputs_sufficient
    assert rules.phase(replace(SECURITY, exchange=Exchange.SH), request.at) is None
    assert rules.phase(replace(SECURITY, confirmed=False), request.at) is None


@pytest.mark.parametrize(
    "action,quantity,account_quantity,allowed",
    [
        (TradingAction.BUY, 99, None, False),
        (TradingAction.BUY, 100, None, True),
        (TradingAction.BUY, 101, None, False),
        (TradingAction.BUY, 1000000, None, True),
        (TradingAction.BUY, 1000100, None, False),
        (TradingAction.SELL, 51, 51, True),
        (TradingAction.SELL, 51, 151, False),
        (TradingAction.SELL, 151, 151, True),
        (TradingAction.SELL, 1000100, 1000100, False),
        (TradingAction.BUY, True, None, False),
    ],
)
def test_quantity_limits_and_entire_account_odd_lot_exception(
    action: TradingAction, quantity: int, account_quantity: int | None, allowed: bool
) -> None:
    rules, request = trade_fixture()
    result = rules.evaluate_trade(replace(request, action=action, quantity=quantity, account_quantity=account_quantity))
    assert result.allowed is allowed


@pytest.mark.parametrize(
    "security,minimum,step,maximum",
    [
        (Security(Exchange.SZ, "300001", True), 100, 100, 300000),
        (Security(Exchange.SH, "688001", True), 200, 1, 100000),
        (Security(Exchange.BJ, "920001", True), 100, 1, 1000000),
    ],
)
def test_each_board_keeps_migrated_quantity_contract(security: Security, minimum: int, step: int, maximum: int) -> None:
    rules, request = trade_fixture()
    assert request.quote is not None and request.inputs is not None
    original = request.inputs
    assert original.boundary_evidence is not None
    evidence = replace(original.boundary_evidence, security=security)
    request = replace(
        request,
        security=security,
        quote=replace(request.quote, request=replace(request.quote.request, security=security)),
        inputs=replace(
            original,
            security=security,
            boundary_evidence=evidence,
            ipo_evidence=evidence,
            corporate_action_evidence=evidence,
        ),
        quantity=minimum,
    )
    result = rules.evaluate_trade(request)
    assert result.allowed
    assert (result.minimum_quantity, result.quantity_step, result.maximum_quantity) == (minimum, step, maximum)
    assert not rules.evaluate_trade(replace(request, quantity=minimum - 1)).allowed
    assert rules.evaluate_trade(replace(request, quantity=maximum)).allowed
    assert not rules.evaluate_trade(replace(request, quantity=maximum + 1)).allowed
    assert rules.evaluate_trade(replace(request, quantity=minimum + 1)).allowed is (step == 1)


def shift_trade(request: RuleRequest, moment: str) -> RuleRequest:
    at = datetime.fromisoformat(f"2026-11-16T{moment}+08:00")
    phase = MarketRulesService().phase(request.security, at)
    assert request.quote is not None and phase is not None

    def stamps(items: tuple[QuoteEvidence, ...]) -> tuple[QuoteEvidence, ...]:
        return tuple(replace(item, source_time=at, fetched_at=at, phase=phase) for item in items)

    quote = request.quote
    fields = tuple(replace(value, evidence=stamps(value.evidence)) for value in quote.fields)
    fields += (QuoteValue(QuoteField.PRECLOSE, Decimal(10), stamps(fields[0].evidence), True),)
    book = replace(quote.book, evidence=stamps(quote.book.evidence)) if quote.book is not None else None
    return replace(request, at=at, quote=replace(quote, fields=fields, book=book))


@pytest.mark.parametrize(
    "moment,buy,sell,cancel",
    [
        ("09:15:00", False, True, True),
        ("09:20:00", False, True, False),
        ("09:25:00", False, False, True),
        ("09:30:00", True, True, True),
        ("11:30:00", False, False, True),
        ("13:00:00", True, True, True),
        ("14:57:00", False, True, False),
        ("15:00:00", False, False, False),
    ],
)
def test_quote_to_rules_consumer_keeps_buy_sell_cancel_phase_boundaries(
    moment: str, buy: bool, sell: bool, cancel: bool
) -> None:
    rules, request = trade_fixture()
    request = shift_trade(request, moment)
    assert rules.evaluate_trade(request).allowed is buy
    assert rules.evaluate_trade(replace(request, action=TradingAction.SELL)).allowed is sell
    cancel_request = replace(request, action=TradingAction.CANCEL, quote=None, inputs=None, quantity=None, price=None)
    assert rules.evaluate_trade(cancel_request).allowed is cancel


def test_same_pricing_mode_does_not_hide_crossing_different_continuous_sessions() -> None:
    rules, request = trade_fixture()
    assert request.quote is not None
    at = request.at.replace(hour=13)
    request = replace(request, at=at)
    assert not rules.evaluate_trade(request).data_valid


def test_rule_version_date_scope_and_beijing_conversion_are_explicit() -> None:
    from market_rules.config import RulesConfig

    rules, request = trade_fixture()
    expired = MarketRulesService(RulesConfig(valid_until=TODAY.replace(day=15)))
    assert not expired.evaluate_trade(request).applicable
    at = request.at.replace(hour=9, minute=15).astimezone(timezone(timedelta(hours=14)))
    assert rules.phase(SECURITY, at) == "opening_auction"
